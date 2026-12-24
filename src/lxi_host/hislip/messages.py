"""The messages of HiSLIP and their format on the network (IVI-6.1, chapter 2)."""

import asyncio
import struct
from dataclasses import dataclass
from enum import IntEnum
from typing import Protocol

_PROLOGUE = b"HS"
# Prologue, message type, control code, message parameter and payload length
_HEADER = struct.Struct("!2sBBIQ")
_CHUNK_SIZE = 65536


class MessageType(IntEnum):
    INITIALIZE = 0
    INITIALIZE_RESPONSE = 1
    FATAL_ERROR = 2
    ERROR = 3
    ASYNC_LOCK = 4
    ASYNC_LOCK_RESPONSE = 5
    DATA = 6
    DATA_END = 7
    DEVICE_CLEAR_COMPLETE = 8
    DEVICE_CLEAR_ACKNOWLEDGE = 9
    ASYNC_REMOTE_LOCAL_CONTROL = 10
    ASYNC_REMOTE_LOCAL_RESPONSE = 11
    TRIGGER = 12
    INTERRUPTED = 13
    ASYNC_INTERRUPTED = 14
    ASYNC_MAXIMUM_MESSAGE_SIZE = 15
    ASYNC_MAXIMUM_MESSAGE_SIZE_RESPONSE = 16
    ASYNC_INITIALIZE = 17
    ASYNC_INITIALIZE_RESPONSE = 18
    ASYNC_DEVICE_CLEAR = 19
    ASYNC_SERVICE_REQUEST = 20
    ASYNC_STATUS_QUERY = 21
    ASYNC_STATUS_RESPONSE = 22
    ASYNC_DEVICE_CLEAR_ACKNOWLEDGE = 23
    ASYNC_LOCK_INFO = 24
    ASYNC_LOCK_INFO_RESPONSE = 25
    GET_DESCRIPTORS = 26
    GET_DESCRIPTORS_RESPONSE = 27
    START_TLS = 28
    ASYNC_START_TLS = 29
    ASYNC_START_TLS_RESPONSE = 30
    END_TLS = 31
    ASYNC_END_TLS = 32
    ASYNC_END_TLS_RESPONSE = 33
    GET_SASL_MECHANISM_LIST = 34
    GET_SASL_MECHANISM_LIST_RESPONSE = 35
    AUTHENTICATION_START = 36
    AUTHENTICATION_EXCHANGE = 37
    AUTHENTICATION_RESULT = 38


class FatalErrorCode(IntEnum):
    """Errors after which the connection is closed."""

    UNIDENTIFIED = 0
    POORLY_FORMED_HEADER = 1
    CHANNELS_NOT_ESTABLISHED = 2
    INVALID_INITIALIZATION = 3
    TOO_MANY_CLIENTS = 4
    SECURE_CONNECTION_FAILED = 5


class ErrorCode(IntEnum):
    """Errors after which the connection continues."""

    UNIDENTIFIED = 0
    UNKNOWN_MESSAGE_TYPE = 1
    UNKNOWN_CONTROL_CODE = 2
    UNKNOWN_VENDOR_MESSAGE = 3
    MESSAGE_TOO_LARGE = 4
    AUTHENTICATION_FAILED = 5


@dataclass(frozen=True)
class Message:
    """One message in either direction."""

    type: MessageType
    control_code: int = 0
    parameter: int = 0
    payload: bytes = b""

    def __bytes__(self) -> bytes:
        header = _HEADER.pack(
            _PROLOGUE, self.type, self.control_code, self.parameter, len(self.payload)
        )
        return header + self.payload


class HislipError(Exception):
    """A message that can't be accepted. The reply tells the other side about it.

    After a FatalErrorCode the connection has to be closed. After an ErrorCode the message has
    been skipped, and the next one can be read.
    """

    def __init__(
        self, code: FatalErrorCode | ErrorCode, text: str, *, type_number: int | None = None
    ) -> None:
        super().__init__(text)
        self.code = code
        self.type_number = type_number
        """The type of the message, if it is known."""
        self.is_fatal: bool = isinstance(code, FatalErrorCode)

    @property
    def reply(self) -> Message:
        message_type = MessageType.FATAL_ERROR if self.is_fatal else MessageType.ERROR
        return Message(message_type, self.code, payload=str(self).encode("ascii", "replace"))


class Reader(Protocol):
    """What read_message() needs, such as an asyncio.StreamReader."""

    async def readexactly(self, n: int, /) -> bytes: ...


async def read_message(reader: Reader, max_payload: int) -> Message | None:
    """Read the next message. Return None if the other side closed the connection before it.

    The payload is limited, because the length comes from the network and could fill the memory.
    Raises HislipError for a message that can't be accepted, and asyncio.IncompleteReadError if
    the connection ends inside a message.
    """
    try:
        header = await reader.readexactly(_HEADER.size)
    except asyncio.IncompleteReadError as error:
        if not error.partial:
            return None
        raise
    prologue, type_number, control_code, parameter, length = _HEADER.unpack(header)
    if prologue != _PROLOGUE:
        raise HislipError(FatalErrorCode.POORLY_FORMED_HEADER, "The message must start with HS")
    if length > max_payload:
        await _skip(reader, length)
        raise HislipError(
            ErrorCode.MESSAGE_TOO_LARGE,
            f"The payload is limited to {max_payload} bytes",
            type_number=type_number,
        )
    payload = await reader.readexactly(length)
    try:
        message_type = MessageType(type_number)
    except ValueError:
        # The upper half of the numbers is free for vendors
        code = (
            ErrorCode.UNKNOWN_VENDOR_MESSAGE
            if type_number >= 128
            else ErrorCode.UNKNOWN_MESSAGE_TYPE
        )
        raise HislipError(code, f"Unknown message type {type_number}") from None
    return Message(message_type, control_code, parameter, payload)


async def _skip(reader: Reader, length: int) -> None:
    while length:
        length -= len(await reader.readexactly(min(length, _CHUNK_SIZE)))
