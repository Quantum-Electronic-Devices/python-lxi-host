"""ONC remote procedure calls (RFC 5531) and their data format XDR (RFC 4506)."""

import asyncio
import struct
from enum import IntEnum
from typing import NamedTuple

_CALL = 0
_REPLY = 1
_RPC_VERSION = 2
_ACCEPTED = 0
_NO_AUTHENTICATION = 0
_LAST_FRAGMENT = 1 << 31


class AcceptStatus(IntEnum):
    """What the server tells about a call that it has understood."""

    SUCCESS = 0
    PROGRAM_UNAVAILABLE = 1
    PROGRAM_MISMATCH = 2
    PROCEDURE_UNAVAILABLE = 3
    GARBAGE_ARGUMENTS = 4


class RpcError(Exception):
    """A call that can't be carried out. The client gets the status."""

    def __init__(self, status: AcceptStatus, details: bytes = b"") -> None:
        super().__init__(status.name)
        self.status = status
        self.details = details


class MalformedError(Exception):
    """The bytes are not a call, so there is no way to answer them."""


class Arguments:
    """Reads the arguments of a call one after the other."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._position = 0

    def _take(self, size: int) -> bytes:
        end = self._position + size
        if end > len(self._data):
            raise RpcError(AcceptStatus.GARBAGE_ARGUMENTS)
        data = self._data[self._position : end]
        self._position = end
        return data

    def unsigned(self) -> int:
        return int.from_bytes(self._take(4), "big")

    def signed(self) -> int:
        return int.from_bytes(self._take(4), "big", signed=True)

    def boolean(self) -> bool:
        return self.unsigned() != 0

    def opaque(self) -> bytes:
        """Bytes of any length, or a string."""
        size = self.unsigned()
        data = self._take(size)
        self._take(-size % 4)
        return data


def pack_unsigned(*values: int) -> bytes:
    return struct.pack(f">{len(values)}I", *values)


def pack_opaque(data: bytes) -> bytes:
    return pack_unsigned(len(data)) + data + bytes(-len(data) % 4)


class Call(NamedTuple):
    id: int
    program: int
    version: int
    procedure: int
    arguments: Arguments

    @classmethod
    def from_bytes(cls, data: bytes) -> "Call":
        header = Arguments(data)
        try:
            call_id, message_type, rpc_version = (header.unsigned() for _ in range(3))
            if message_type != _CALL or rpc_version != _RPC_VERSION:
                raise MalformedError("This is not a call of RPC version 2")
            program, version, procedure = (header.unsigned() for _ in range(3))
            # Who the client claims to be, and how it proves that. Nothing here depends on it.
            for _ in range(2):
                header.unsigned()
                header.opaque()
        except RpcError:
            raise MalformedError("The call is too short") from None
        return cls(call_id, program, version, procedure, header)

    def check(self, program: int, version: int) -> None:
        """Raise an RpcError if the call is for another program."""
        if self.program != program:
            raise RpcError(AcceptStatus.PROGRAM_UNAVAILABLE)
        if self.version != version:
            # The lowest and the highest version that there is
            raise RpcError(AcceptStatus.PROGRAM_MISMATCH, pack_unsigned(version, version))

    def reply(self, result: bytes, status: AcceptStatus = AcceptStatus.SUCCESS) -> bytes:
        header = pack_unsigned(self.id, _REPLY, _ACCEPTED, _NO_AUTHENTICATION, 0, status)
        return header + result


async def read_record(reader: asyncio.StreamReader, max_length: int) -> bytes | None:
    """Return the next message of a TCP connection, or None at its end."""
    record = b""
    while True:
        try:
            header = int.from_bytes(await reader.readexactly(4), "big")
        except asyncio.IncompleteReadError:
            return None
        size = header & ~_LAST_FRAGMENT
        if len(record) + size > max_length:
            raise MalformedError("The call is too long")
        try:
            record += await reader.readexactly(size)
        except asyncio.IncompleteReadError:
            return None
        if header & _LAST_FRAGMENT:
            return record


def pack_record(message: bytes) -> bytes:
    return pack_unsigned(len(message) | _LAST_FRAGMENT) + message
