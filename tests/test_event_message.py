from copy import replace
from typing import TypedDict

import pytest

from lxi_host.events import DataField, DataKind, EventMessage

SECOND = 10**9
MESSAGE = EventMessage(
    "LAN0",
    time=2 * SECOND + 0x111,
    data=(
        DataField(4, bytes(range(1, 9))),
        DataField(DataKind.ASCII, b"Hello"),
        DataField(DataKind.INT16, bytes([0x01, 0x02, 0xFF, 0xFE])),
    ),
    sequence=0x1357FEFF,
)
OCTETS = bytes.fromhex(
    "4C5849 00 4C414E30000000000000000000000000 1357FEFF 00000002 00000111 0000 0000 0004"
    "0008 04 0102030405060708 0005 FF 48656C6C6F 0004 FC 0102FFFE 0000"
)


def test_octets() -> None:
    assert MESSAGE.to_bytes() == OCTETS
    assert EventMessage.from_bytes(OCTETS) == MESSAGE


class Changes(TypedDict, total=False):
    name: str
    domain: int
    time: int
    is_true: bool
    is_error: bool
    is_acknowledgement: bool
    is_stateless: bool


@pytest.mark.parametrize(
    ("changes", "flags"),
    [
        ({"is_true": False}, 0),
        ({"is_error": True}, 0b101),
        ({"is_acknowledgement": True}, 0b1100),
        ({"is_stateless": True}, 0b10100),
    ],
)
def test_flags(changes: Changes, flags: int) -> None:
    message = replace(EventMessage("LAN0"), **changes)
    octets = message.to_bytes()
    assert octets[36:38] == flags.to_bytes(2)
    assert EventMessage.from_bytes(octets) == message


@pytest.mark.parametrize("time", [None, 1, (1 << 32) * SECOND, (1 << 48) * SECOND - 1])
def test_time(time: int | None) -> None:
    message = EventMessage("LAN0", time=time)
    assert EventMessage.from_bytes(message.to_bytes()) == message


def test_name_is_cut() -> None:
    message = EventMessage("WaitingForTriggerOfSomething", domain=255)
    received = EventMessage.from_bytes(message.to_bytes())
    assert (received.name, received.domain) == ("WaitingForTrigge", 255)


def test_sequence_starts_again() -> None:
    octets = EventMessage("LAN0", sequence=1 << 32).to_bytes()
    assert EventMessage.from_bytes(octets).sequence == 0


@pytest.mark.parametrize("end", [b"", b"\0"])
def test_message_without_an_end(end: bytes) -> None:
    """LXI also allows that the fields end with the packet."""
    assert EventMessage.from_bytes(OCTETS[:-2] + end) == MESSAGE


@pytest.mark.parametrize(
    ("octets", "text"),
    [
        (OCTETS[:37], "too short"),
        (b"LXJ" + OCTETS[3:], "not an LXI event message"),
        (OCTETS[:28] + (SECOND).to_bytes(4) + OCTETS[32:], "time is not valid"),
        (OCTETS[:4] + b"L\0N" + OCTETS[7:], "must be ASCII"),
        (OCTETS[:4] + b"\xff" + OCTETS[5:], "ascii"),
        (OCTETS[:45], "cut off"),
        (OCTETS[:38] + b"\0\1", "cut off"),
    ],
)
def test_message_that_is_not_valid(octets: bytes, text: str) -> None:
    with pytest.raises(ValueError, match=text):
        EventMessage.from_bytes(octets)


@pytest.mark.parametrize(
    "changes",
    [{"name": "Ä"}, {"domain": 256}, {"domain": -1}, {"time": 0}, {"time": (1 << 48) * SECOND}],
)
def test_message_that_can_not_be_sent(changes: Changes) -> None:
    with pytest.raises(ValueError):
        replace(MESSAGE, **changes)


@pytest.mark.parametrize(("kind", "data"), [(128, b"1"), (-129, b"1"), (0, b""), (0, bytes(65536))])
def test_field_that_can_not_be_sent(kind: int, data: bytes) -> None:
    with pytest.raises(ValueError):
        DataField(kind, data)
