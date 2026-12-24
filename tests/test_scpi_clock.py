from datetime import UTC, datetime, timedelta

import pytest
from loops import run_shared

from lxi_host.scpi import Identity, Instrument, Session


class Clock:
    def __init__(self) -> None:
        self.time = datetime(2024, 12, 31, 23, 30, 5, 250000, UTC)
        self.instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
        self.instrument.add_clock_commands(self.set_time, lambda: self.time)
        self.session = Session(self.instrument)
        self.ask("SYST:TZON 0")

    async def set_time(self, time: datetime) -> None:
        self.time = time

    def ask(self, message: str) -> str | None:
        return run_shared(self.session.execute(message))


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.mark.parametrize(
    "zone, answer",
    [
        ("0", "0,0;2024,12,31;23,30,5.250000"),
        ("1", "1,0;2025,1,1;0,30,5.250000"),
        ("5,45", "5,45;2025,1,1;5,15,5.250000"),
        ("-3,-30", "-3,-30;2024,12,31;20,0,5.250000"),
    ],
)
def test_time_zones(clock: Clock, zone: str, answer: str) -> None:
    assert clock.ask(f"SYST:TZON {zone};TZON?;DATE?;TIME?") == answer


def test_setting_the_clock(clock: Clock) -> None:
    clock.ask("SYST:TZON 2;DATE 2028,2,29;TIME 12,59,60")
    assert clock.ask("SYST:DATE?;TIME?") == "2028,2,29;13,0,0.000000"
    assert clock.time == datetime(2028, 2, 29, 11, tzinfo=UTC)


@pytest.mark.parametrize(
    "command",
    ["DATE 2027,2,29", "DATE 0,1,1", "DATE 1E30,1,1", "TIME 24,0,0", "TIME 0,0,61", "TZON 13"],
)
def test_wrong_times(clock: Clock, command: str) -> None:
    time = clock.time
    clock.ask(f"SYST:{command}")
    assert clock.ask("SYST:ERR:CODE:ALL?") == "-222"
    assert clock.time == time


def test_clock_of_the_computer() -> None:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    instrument.add_clock_commands()
    session = Session(instrument)
    answer = run_shared(session.execute("SYST:TZON 0;DATE?;TIME?"))
    assert answer is not None
    time = datetime.strptime(answer.partition(".")[0], "%Y,%m,%d;%H,%M,%S")
    assert abs(time.replace(tzinfo=UTC) - datetime.now(UTC)) < timedelta(seconds=10)
    run_shared(session.execute("SYST:TIME 0,0,0"))
    assert run_shared(session.execute("SYST:ERR:CODE:ALL?")) == "-113"
