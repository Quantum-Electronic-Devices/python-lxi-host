import time

import pytest
from loops import run_shared

from lxi_host.scpi import Context, Identity, Instrument, Session, Timer


class Bench:
    def __init__(self) -> None:
        self.now = 100.0
        self.instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
        self.timer = Timer(self.instrument)
        self.session = Session(self.instrument)

        @self.instrument.command("*RST")
        async def reset(context: Context) -> None:
            pass

    def ask(self, message: str) -> str | None:
        return run_shared(self.session.execute(message))


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch) -> Bench:
    bench = Bench()
    monkeypatch.setattr(time, "monotonic", lambda: bench.now)
    return bench


def test_start_and_stop(bench: Bench) -> None:
    assert bench.ask("SYST:TIME:TIM?;TIM:COUN?") == "0;0.0"
    bench.now += 5
    assert bench.ask("SYST:TIME:TIM ON;TIM?;TIM:COUN?") == "1;0.0"
    bench.now += 2.5
    # Starting it again changes nothing
    assert bench.ask("SYST:TIME:TIM:STAT ON;COUN?") == "2.5"
    bench.now += 1
    bench.ask("SYST:TIME:TIM OFF")
    bench.now += 1
    assert bench.ask("SYST:TIME:TIM?;TIM:COUN?") == "0;3.5"
    bench.ask("SYST:TIME:TIM ON")
    bench.now += 1
    assert bench.timer.value == 4.5


def test_set_value(bench: Bench) -> None:
    assert bench.ask("SYST:TIME:TIM:COUN 10;COUN?;STAT?") == "10.0;0"
    bench.ask("SYST:TIME:TIM ON")
    bench.now += 3
    assert bench.ask("SYST:TIME:TIM:COUN 1 MIN;STAT?") == "1"
    bench.now += 2
    assert bench.ask("SYST:TIME:TIM:COUN?;COUN DEF;COUN?") == "62.0;0.0"


def test_reset(bench: Bench) -> None:
    bench.ask("SYST:TIME:TIM ON")
    bench.now += 3
    bench.ask("*RST")
    bench.now += 3
    assert bench.ask("SYST:TIME:TIM?;TIM:COUN?") == "0;0.0"
