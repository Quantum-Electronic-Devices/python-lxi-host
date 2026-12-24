"""The clock of a Linux computer that the service ptp4l of linuxptp keeps right with IEEE 1588."""

import asyncio
import logging
import socket
import struct
import time
from enum import IntEnum
from typing import NamedTuple

from .clock import NANOSECONDS
from .ptp import ClockState, ClockStatus

_logger = logging.getLogger(__name__)

# Since linuxptp 3.2. Unlike the other one, all users can read from it.
DEFAULT_SOCKET = "/var/run/ptp4lro"

# Not all builds of Python know this clock of Linux
_CLOCK_TAI = 11
_TIMEOUT = 2
_MAX_MESSAGE_SIZE = 1500

# Message type, version, length, domain, flags, correction, source, sequence, control and interval
_HEADER = struct.Struct(">BBHBxHq4x10sHBb")
# Target, hops, action, TLV type, its length, and what it is about
_MANAGEMENT = struct.Struct(">10sBBBxHHH")
_ALL_PORTS = b"\xff" * 10
_MANAGEMENT_MESSAGE = 0xD
_MANAGEMENT_CONTROL = 4
_MANAGEMENT_TLV = 1
_VERSION = 2
_GET = 0
_RESPONSE = 2

# Flags, number of ports, and the identity of the clock
_DEFAULT_DATA = struct.Struct(">BxHBIB8sBx")
# Parent, is it observed, its variance, phase rate, priority, quality, priority, grandmaster
_PARENT_DATA = struct.Struct(">8sH?xHiBIB8s")
_TIME_DATA = struct.Struct(">hBB")
_PORT_DATA = struct.Struct(">10sB")
_OFFSET_IS_VALID = 1 << 2

_UNKNOWN_VARIANCE = 0xFFFF
_TIME_SOURCES = {
    0x10: "ATOMIC_CLOCK",
    0x20: "GPS",
    0x30: "TERRESTRIAL_RADIO",
    0x40: "PTP",
    0x50: "NTP",
    0x60: "HAND_SET",
    0x90: "OTHER",
    0xA0: "INTERNAL_OSCILLATOR",
}
# If the clock has several ports, the first of these states that one of them has counts
_PORT_STATES = {
    9: ClockState.SLAVE,
    8: ClockState.UNCALIBRATED,
    6: ClockState.MASTER,
    7: ClockState.PASSIVE,
    2: ClockState.FAULTY,
    3: ClockState.DISABLED,
}


class _DataSet(IntEnum):
    DEFAULT = 0x2000
    PARENT = 0x2002
    TIME = 0x2003
    PORT = 0x2004


class _Answer(NamedTuple):
    data_set: int
    data: bytes


def read_time() -> int:
    """Return the nanoseconds since the start of 1970 in TAI, the time scale of IEEE 1588.

    This is the clock of the system, so ptp4l or phc2sys must set it.
    """
    return time.clock_gettime_ns(_CLOCK_TAI)


class PtpService:
    """Asks ptp4l about the state of the clock."""

    def __init__(self, path: str = DEFAULT_SOCKET, *, domain: int = 0) -> None:
        """The domain has to be the one in the settings of ptp4l, which this class can't change."""
        self.domain = domain
        self._path = path

    async def read_status(self) -> ClockStatus:
        """Return what LXI wants to show. Without an answer from ptp4l, the clock is faulty."""
        try:
            async with asyncio.timeout(_TIMEOUT):
                return await self._read_status()
        except (OSError, ValueError, struct.error) as error:
            _logger.warning("ptp4l does not tell its state: %s", str(error) or "no answer")
            return ClockStatus(
                read_time(), ClockState.FAULTY, "Unavailable", "Unavailable", domain=self.domain
            )

    async def _read_status(self) -> ClockStatus:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            # Linux chooses a name, so that there is no file to delete later
            sock.bind("")
            sock.connect(self._path)
            (default,) = await self._ask(sock, _DataSet.DEFAULT)
            _, ports, _, _, _, identity, _ = _DEFAULT_DATA.unpack_from(default)
            (parent,) = await self._ask(sock, _DataSet.PARENT)
            (time_data,) = await self._ask(sock, _DataSet.TIME)
            states = [
                _PORT_DATA.unpack_from(port)[1]
                for port in await self._ask(sock, _DataSet.PORT, ports)
            ]
        parent_id, _, is_observed, variance, _, _, _, _, master_id = _PARENT_DATA.unpack_from(
            parent
        )
        utc_offset, flags, source = _TIME_DATA.unpack_from(time_data)
        now = read_time()
        if flags & _OFFSET_IS_VALID and round((now - time.time_ns()) / NANOSECONDS) != utc_offset:
            _logger.warning("The system does not know that TAI is %s s ahead of UTC", utc_offset)
        return ClockStatus(
            time=now,
            state=next(
                (state for number, state in _PORT_STATES.items() if number in states),
                ClockState.OTHER,
            ),
            grandmaster=_format_identity(master_id),
            parent=_format_identity(parent_id),
            traceability=_TIME_SOURCES.get(source, f"0x{source:02X}"),
            variance=(
                _read_variance(variance) if is_observed and variance != _UNKNOWN_VARIANCE else None
            ),
            source="Own clock" if master_id == identity else "IEEE 1588 PTP",
            domain=self.domain,
            version=_VERSION,
        )

    async def _ask(self, sock: socket.socket, data_set: _DataSet, count: int = 1) -> list[bytes]:
        """Return the answers, which are one for each port or one for the clock."""
        loop = asyncio.get_running_loop()
        await loop.sock_sendall(sock, self._create_question(data_set))
        answers: list[bytes] = []
        while len(answers) < count:
            answer = _parse_answer(await loop.sock_recv(sock, _MAX_MESSAGE_SIZE))
            if answer.data_set == data_set:
                answers.append(answer.data)
        return answers

    def _create_question(self, data_set: _DataSet) -> bytes:
        length = _HEADER.size + _MANAGEMENT.size
        header = _HEADER.pack(
            _MANAGEMENT_MESSAGE,
            _VERSION,
            length,
            self.domain,
            0,
            0,
            bytes(10),
            0,
            _MANAGEMENT_CONTROL,
            0x7F,
        )
        return header + _MANAGEMENT.pack(_ALL_PORTS, 0, 0, _GET, _MANAGEMENT_TLV, 2, data_set)


def _parse_answer(message: bytes) -> _Answer:
    _, _, _, action, tlv_type, length, data_set = _MANAGEMENT.unpack_from(message, _HEADER.size)
    if action != _RESPONSE or tlv_type != _MANAGEMENT_TLV:
        raise ValueError("the answer is an error")
    begin = _HEADER.size + _MANAGEMENT.size
    return _Answer(data_set, message[begin : begin + length - 2])


def _read_variance(value: int) -> float:
    """IEEE 1588 stores the logarithm of the variance, which is in square seconds."""
    variance: float = 2 ** ((value - 0x8000) / 256) * NANOSECONDS**2
    return variance


def _format_identity(identity: bytes) -> str:
    """Return the MAC address if the clock has got its identity from it."""
    if identity[3:5] == b"\xff\xfe":
        identity = identity[:3] + identity[5:]
    return identity.hex(":").upper()
