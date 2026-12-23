"""The port mapper (RFC 1833, version 2) tells clients which port a program listens on.

VXI-11 has no port of its own, so its clients ask here first. They also find devices by asking all
computers of the network at once.
"""

import asyncio
import logging
from collections.abc import Mapping
from enum import IntEnum
from typing import override

from .._server import StreamServer
from .rpc import (
    AcceptStatus,
    Arguments,
    Call,
    MalformedError,
    RpcError,
    pack_opaque,
    pack_record,
    pack_unsigned,
    read_record,
)

DEFAULT_PORT = 111

_PROGRAM = 100000
_VERSION = 2
_TCP = 6
_MAX_CALL_LENGTH = 1024

_logger = logging.getLogger(__name__)


class _Procedure(IntEnum):
    NULL = 0
    GET_PORT = 3
    DUMP = 4
    CALL = 5


class PortMapper(StreamServer):
    """Answers over TCP and UDP. Clients can't register programs of their own."""

    def __init__(
        self,
        programs: Mapping[tuple[int, int], int],
        host: str | None = None,
        port: int = DEFAULT_PORT,
    ) -> None:
        """The programs are the TCP ports by program number and version. They can change."""
        super().__init__(host, port)
        self._programs = programs
        self._transport: asyncio.DatagramTransport | None = None

    @property
    def udp_port(self) -> int:
        """Differs from the TCP port only if that was 0."""
        if self._transport is None:
            return self._port
        port: int = self._transport.get_extra_info("sockname")[1]
        return port

    @override
    async def start(self) -> None:
        await super().start()
        try:
            self._transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: _Datagrams(self), local_addr=(self._host or "0.0.0.0", self._port)
            )
        except BaseException:
            await self.close()
            raise

    @override
    async def close(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None
        await super().close()

    @override
    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while (record := await read_record(reader, _MAX_CALL_LENGTH)) is not None:
                writer.write(pack_record(self.answer(record)))
                await writer.drain()
        except MalformedError as error:
            _logger.info("Closed the connection of a client: %s", error)

    def answer(self, message: bytes) -> bytes:
        call = Call.from_bytes(message)
        try:
            call.check(_PROGRAM, _VERSION)
            return call.reply(self._run(call.procedure, call.arguments))
        except RpcError as error:
            return call.reply(error.details, error.status)

    def answer_datagram(self, message: bytes) -> bytes:
        """Raises an RpcError if the call can't be carried out."""
        call = Call.from_bytes(message)
        call.check(_PROGRAM, _VERSION)
        if call.procedure == _Procedure.DUMP:
            # The sender of a datagram can be forged, so never answer with much more than was sent
            raise RpcError(AcceptStatus.PROCEDURE_UNAVAILABLE)
        return call.reply(self._run(call.procedure, call.arguments))

    def _run(self, procedure: int, arguments: Arguments) -> bytes:
        match procedure:
            case _Procedure.NULL:
                return b""
            case _Procedure.GET_PORT:
                key = arguments.unsigned(), arguments.unsigned()
                port = self._programs.get(key, 0) if arguments.unsigned() == _TCP else 0
                return pack_unsigned(port)
            case _Procedure.DUMP:
                entries = [
                    pack_unsigned(1, program, version, _TCP, port)
                    for (program, version), port in self._programs.items()
                ]
                return b"".join(entries) + pack_unsigned(0)
            case _Procedure.CALL:
                # Only the procedure 0, which does nothing. It shows that the program is there.
                key = arguments.unsigned(), arguments.unsigned()
                if key in self._programs and arguments.unsigned() == 0:
                    return pack_unsigned(self._programs[key]) + pack_opaque(b"")
        raise RpcError(AcceptStatus.PROCEDURE_UNAVAILABLE)


class _Datagrams(asyncio.DatagramProtocol):
    """The UDP side. Each datagram is a call."""

    def __init__(self, port_mapper: PortMapper) -> None:
        self._port_mapper = port_mapper

    @override
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        assert isinstance(transport, asyncio.DatagramTransport)
        self._transport = transport

    @override
    def datagram_received(self, data: bytes, address: tuple[str | int, ...]) -> None:
        try:
            reply = self._port_mapper.answer_datagram(data)
        except (MalformedError, RpcError):
            # The call went to all computers of the network, so only those that can help answer
            return
        self._transport.sendto(reply, address)
