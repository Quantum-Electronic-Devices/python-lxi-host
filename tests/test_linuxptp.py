import asyncio
import re
import socket
import struct
import sys
import time
from pathlib import Path
from typing import TypedDict, Unpack

import pytest

from lxi_host import linuxptp
from lxi_host.linuxptp import PtpService
from lxi_host.ptp import ClockState, ClockStatus

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="ptp4l only runs on Linux")

OWN = bytes.fromhex("001122FFFE334455")
MASTER = bytes.fromhex("0102030405060708")
UTC_OFFSET = 37
SLAVE = 9


class Options(TypedDict, total=False):
    states: tuple[int, ...]
    variance: int | None
    is_offset_valid: bool
    action: int


class FakeService:
    """Answers like ptp4l."""

    def __init__(
        self,
        path: str,
        states: tuple[int, ...] = (SLAVE,),
        variance: int | None = None,
        is_offset_valid: bool = False,
        action: int = 2,
    ) -> None:
        self.questions: list[bytes] = []
        self.action = action
        observed = (0, 0xFFFF) if variance is None else (1, variance)
        self.answers = {
            0x2000: [
                struct.pack(">BxH BBBH B8s Bx", 1, len(states), 128, 248, 0xFE, 0xFFFF, 128, OWN, 5)
            ],
            0x2002: [
                struct.pack(">8sH Bx Hi BBBH B8s", MASTER, 1, *observed, 0, 1, 6, 33, 0, 1, MASTER)
            ],
            0x2003: [struct.pack(">hBB", UTC_OFFSET, is_offset_valid << 2, 0x20)],
            0x2004: [struct.pack(">8sHB15x", OWN, n + 1, state) for n, state in enumerate(states)],
        }
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.sock.bind(path)
        asyncio.get_running_loop().add_reader(self.sock, self.answer)

    def answer(self) -> None:
        question, address = self.sock.recvfrom(1500)
        self.questions.append(question)
        (data_set,) = struct.unpack(">H", question[-2:])
        if data_set == 0x2002:
            # Something that nobody has asked for
            self.send(0x2003, b"", address)
        for data in self.answers[data_set]:
            self.send(data_set, data, address)

    def send(self, data_set: int, data: bytes, address: bytes) -> None:
        message = bytearray(48 + 6 + len(data))
        message[46] = self.action
        message[48:54] = struct.pack(">HHH", 1, len(data) + 2, data_set)
        message[54:] = data
        self.sock.sendto(message, address)

    def close(self) -> None:
        asyncio.get_running_loop().remove_reader(self.sock)
        self.sock.close()


def read_status(tmp_path: Path, **options: Unpack[Options]) -> tuple[ClockStatus, list[bytes]]:
    async def run() -> tuple[ClockStatus, list[bytes]]:
        path = str(tmp_path / "ptp4l")
        service = FakeService(path, **options)
        status = await PtpService(path, domain=5).read_status()
        service.close()
        return status, service.questions

    return asyncio.run(run())


@pytest.fixture
def no_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(linuxptp, "read_time", lambda: 42)


@pytest.mark.usefixtures("no_time")
def test_status(tmp_path: Path) -> None:
    status, questions = read_status(tmp_path)
    assert status == ClockStatus(
        time=42,
        state=ClockState.SLAVE,
        grandmaster="01:02:03:04:05:06:07:08",
        parent="01:02:03:04:05:06:07:08",
        traceability="GPS",
        domain=5,
    )
    # Management message, version 2, 54 bytes, domain 5, for all ports, GET DEFAULT_DATA_SET
    assert questions[0] == bytes.fromhex(
        f"0D02 0036 05 {'00' * 27} 04 7F {'FF' * 10} 00000000 0001 0002 2000"
    )


def test_own_clock(tmp_path: Path) -> None:
    async def run() -> ClockStatus:
        path = str(tmp_path / "ptp4l")
        fake = FakeService(path, states=(6,))
        fake.answers[0x2002] = [fake.answers[0x2002][0].replace(MASTER, OWN)]
        fake.answers[0x2003] = [b"\0\x25\0\x01"]
        status = await PtpService(path).read_status()
        fake.close()
        return status

    status = asyncio.run(run())
    assert (status.state, status.source) == (ClockState.MASTER, "Own clock")
    assert (status.grandmaster, status.traceability) == ("00:11:22:33:44:55", "0x01")


@pytest.mark.parametrize(
    ("states", "state"),
    [
        ((1,), ClockState.OTHER),
        ((4, 3), ClockState.DISABLED),
        ((6, 9, 2), ClockState.SLAVE),
        ((6, 8), ClockState.UNCALIBRATED),
    ],
)
def test_states_of_the_ports(tmp_path: Path, states: tuple[int, ...], state: ClockState) -> None:
    assert read_status(tmp_path, states=states)[0].state == state


def test_variance(tmp_path: Path) -> None:
    # 2 ** -60 square seconds
    status, _ = read_status(tmp_path, variance=0x8000 - 60 * 256)
    assert status.variance == pytest.approx(0.8674, abs=1e-4)


@pytest.mark.parametrize("known", [0, UTC_OFFSET])
def test_system_without_tai(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, known: int
) -> None:
    monkeypatch.setattr(linuxptp, "read_time", lambda: time.time_ns() + known * 10**9)
    read_status(tmp_path, is_offset_valid=True)
    assert ("does not know that TAI is 37 s" in caplog.text) == (known == 0)


def test_faults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(linuxptp, "_TIMEOUT", 0.05)
    status = asyncio.run(PtpService(str(tmp_path / "missing")).read_status())
    assert (status.state, status.parent) == (ClockState.FAULTY, "Unavailable")
    assert read_status(tmp_path, action=3)[0].state == ClockState.FAULTY
    assert re.findall(r"tell its state: (.*)", caplog.text)[1] == "the answer is an error"
    (tmp_path / "ptp4l").unlink()
    # One of two ports does not answer
    (tmp_path / "other").mkdir()

    async def run() -> ClockStatus:
        path = str(tmp_path / "other" / "ptp4l")
        fake = FakeService(path, states=(9, 9))
        fake.answers[0x2004].pop()
        status = await PtpService(path).read_status()
        fake.close()
        return status

    assert asyncio.run(run()).state == ClockState.FAULTY
    assert "no answer" in caplog.text


def test_time() -> None:
    """Without PTP, the difference to UTC is often 0, otherwise it is less than a minute."""
    assert -(10**9) < linuxptp.read_time() - time.time_ns() < 60 * 10**9
