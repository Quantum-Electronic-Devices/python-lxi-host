"""The format of the messages (LXI Event Messaging Extended Function 1.1, chapter 4)."""

import struct
from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum
from typing import Self, override

_MAGIC = b"LXI"
# Magic value, domain, name, sequence, seconds, nanoseconds, their fraction, epoch and flags
_HEADER = struct.Struct(">3sB16sIIIHHH")
_FIELD = struct.Struct(">Hb")
_LENGTH = struct.Struct(">H")
_END = _LENGTH.pack(0)
_NANOSECONDS = 10**9

_IS_ERROR = 1 << 0
_IS_TRUE = 1 << 2
_IS_ACKNOWLEDGEMENT = 1 << 3
_IS_STATELESS = 1 << 4

HEADER_SIZE = _HEADER.size
MAX_NAME_LENGTH = 16
MAX_DATA_LENGTH = 0xFFFF


class DataKind(IntEnum):
    """What the data of a field is. Users define the meaning of the kinds from 0 to 127."""

    ASCII = -1
    INT8 = -2
    UINT8 = -3
    INT16 = -4
    UINT16 = -5
    INT32 = -6
    UINT32 = -7
    INT64 = -8
    UINT64 = -9
    FLOAT32 = -10
    FLOAT64 = -11
    FLOAT128 = -12
    UTF8 = -13
    JSON = -14
    XML = -15
    OCTETS = -16


@dataclass(frozen=True)
class DataField:
    """Something that belongs to an event. A field with numbers can have more than one of them."""

    kind: int
    """A DataKind, or a number from 0 to 127 that the user has chosen."""
    data: bytes
    """Numbers have the most significant byte first."""

    def __post_init__(self) -> None:
        if not -128 <= self.kind <= 127:
            raise ValueError("The kind must be from -128 to 127")
        if not 0 < len(self.data) <= MAX_DATA_LENGTH:
            raise ValueError(f"A field has 1 to {MAX_DATA_LENGTH} bytes")


@dataclass(frozen=True)
class EventMessage:
    """Tells other devices that an event has happened, or when it will."""

    name: str
    """LXI defines LAN0 to LAN7 and some others. Only the first 16 characters are sent."""
    is_true: bool = True
    """The state of the signal after the event. Only for events that are not stateless."""
    is_stateless: bool = False
    """True if the event does not come from a signal that is on or off."""
    time: int | None = None
    """Nanoseconds since the start of 1970 in TAI, as in IEEE 1588. None means now."""
    data: Sequence[DataField] = ()
    domain: int = 0
    """From 0 to 255. Devices ignore the messages of other domains."""
    sequence: int = 0
    is_error: bool = False
    is_acknowledgement: bool = False

    def __post_init__(self) -> None:
        if not self.name.isascii() or "\0" in self.name:
            raise ValueError("The name must be ASCII")
        if not 0 <= self.domain <= 0xFF:
            raise ValueError("The domain must be from 0 to 255")
        if self.time is not None and not 0 < self.time < _NANOSECONDS << 48:
            raise ValueError("IEEE 1588 can't represent this time")

    def to_bytes(self) -> bytes:
        seconds, nanoseconds = divmod(self.time or 0, _NANOSECONDS)
        flags = (
            _IS_ERROR * self.is_error
            | _IS_TRUE * self.is_true
            | _IS_ACKNOWLEDGEMENT * self.is_acknowledgement
            | _IS_STATELESS * self.is_stateless
        )
        header = _HEADER.pack(
            _MAGIC,
            self.domain,
            self.name[:MAX_NAME_LENGTH].encode("ascii"),
            self.sequence & 0xFFFFFFFF,
            seconds & 0xFFFFFFFF,
            nanoseconds,
            0,
            seconds >> 32,
            flags,
        )
        fields = [_FIELD.pack(len(field.data), field.kind) + field.data for field in self.data]
        return b"".join([header, *fields, _END])

    @override
    def __str__(self) -> str:
        """Describe the message for a log."""
        parts = [self.name or "null event"]
        if not self.is_stateless:
            parts.append("on" if self.is_true else "off")
        if self.time is not None:
            seconds, nanoseconds = divmod(self.time, _NANOSECONDS)
            parts.append(f"at {seconds}.{nanoseconds:09}")
        if self.is_error:
            parts.append("(error)")
        if self.is_acknowledgement:
            parts.append("(acknowledgement)")
        return " ".join(parts)

    @classmethod
    def from_bytes(cls, message: bytes) -> Self:
        """Raises a ValueError if this is not a message that LXI allows."""
        if len(message) < HEADER_SIZE:
            raise ValueError("The message is too short")
        magic, domain, name, sequence, seconds, nanoseconds, _, epoch, flags = _HEADER.unpack_from(
            message
        )
        if magic != _MAGIC:
            raise ValueError("This is not an LXI event message")
        if nanoseconds >= _NANOSECONDS:
            raise ValueError("The time is not valid")
        time = (epoch << 32 | seconds) * _NANOSECONDS + nanoseconds
        return cls(
            name=name.rstrip(b"\0").decode("ascii"),
            is_true=bool(flags & _IS_TRUE),
            is_stateless=bool(flags & _IS_STATELESS),
            time=time or None,
            data=_read_fields(message[HEADER_SIZE:]),
            domain=domain,
            sequence=sequence,
            is_error=bool(flags & _IS_ERROR),
            is_acknowledgement=bool(flags & _IS_ACKNOWLEDGEMENT),
        )


def _read_fields(rest: bytes) -> tuple[DataField, ...]:
    """The fields end with a length of zero, or with the message."""
    fields = []
    while len(rest) >= _LENGTH.size and rest[: _LENGTH.size] != _END:
        if len(rest) < _FIELD.size:
            raise ValueError("The message is cut off")
        length, kind = _FIELD.unpack_from(rest)
        data = rest[_FIELD.size : _FIELD.size + length]
        if len(data) < length:
            raise ValueError("The message is cut off")
        fields.append(DataField(kind, data))
        rest = rest[_FIELD.size + length :]
    return tuple(fields)
