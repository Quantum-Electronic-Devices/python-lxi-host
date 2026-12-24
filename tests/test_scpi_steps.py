import pytest
from loops import run_shared

from lxi_host.scpi import Context, Identity, Instrument, Number, Session, Step


class Bench:
    def __init__(
        self, value: float, step: Step | None, unit: str = "V", has_query: bool = True
    ) -> None:
        self.instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
        self.value = value

        @self.instrument.command(
            "SOURce#:VOLTage[:LEVel]", Number(unit, maximum=1000, optional=True, step=step)
        )
        async def set_voltage(context: Context, voltage: int = 0) -> None:
            self.value = voltage

        if has_query:

            @self.instrument.command("SOURce#:VOLTage[:LEVel]?")
            async def get_voltage(context: Context) -> float:
                return self.value

    def run(self, message: str) -> tuple[str | None, str]:
        session = Session(self.instrument)
        return run_shared(session.execute(message)), session.errors.pop()


@pytest.mark.parametrize(
    "value, step, up, down",
    [
        (0.2, Step(0.1), 0.3, 0.1),
        (0, Step(1e-6), 1e-6, -1e-6),
        (1, Step(0, mode="L125"), 2, 0.5),
        (0.0025, Step(0, mode="L125"), 0.005, 0.002),
        (9.9, Step(0, mode="L125"), 10, 5),
        (100, Step(0, mode="L13"), 300, 30),
        (0.3, Step(0, mode="L13"), 1, 0.1),
        (1, Step(0, per_decade=3, mode="LOGarithmic"), 10 ** (1 / 3), 10 ** (-1 / 3)),
        (5, Step(0, mode="LOG"), 10, 1),
    ],
)
def test_steps(value: float, step: Step, up: float, down: float) -> None:
    bench = Bench(value, step)
    assert bench.run("SOUR2:VOLT UP") == (None, '0,"No error"')
    assert bench.value == pytest.approx(up, rel=1e-12)
    bench.value = value
    bench.run("SOUR:VOLT:LEV down")
    assert bench.value == pytest.approx(down, rel=1e-12)


def test_logarithmic_steps_meet_the_same_values() -> None:
    bench = Bench(1, Step(0, per_decade=3, mode="LOG"))
    bench.run(":SOUR:VOLT UP;" * 6)
    assert bench.value == pytest.approx(100)
    bench.run(":SOUR:VOLT DOWN;" * 9)
    assert bench.value == pytest.approx(0.1)


def test_clients_change_the_step() -> None:
    bench = Bench(1, Step(0.1))
    commands = "SOUR:VOLT:STEP 20 mV;STEP:PDEC 4;MODE LOG;:SOUR:VOLT:STEP?;STEP:PDEC?;MODE?"
    assert bench.run(commands) == ("0.02;4.0;LOG", '0,"No error"')
    bench.run("SOUR:VOLT:STEP:MODE LIN;:SOUR:VOLT UP")
    assert bench.value == 1.02


def test_step_of_a_logarithmic_unit() -> None:
    bench = Bench(1, Step(1), unit="dBm")
    assert bench.run("SOUR:VOLT:STEP 3 DB;:SOUR:VOLT UP") == (None, '0,"No error"')
    assert bench.value == 4


@pytest.mark.parametrize(
    "value, step, command, error",
    [
        (1000, Step(1), "UP", -222),
        (0, Step(0, mode="L13"), "UP", -221),
        (-1, Step(0, mode="LOG"), "DOWN", -221),
        (1, None, "UP", -148),
        (1, Step(1), "UP,1", -108),
    ],
)
def test_wrong_steps(value: int, step: Step | None, command: str, error: int) -> None:
    bench = Bench(value, step)
    assert bench.run(f"SOUR:VOLT {command}")[1].startswith(f"{error},")
    assert bench.value == value


def test_steps_need_one_parameter() -> None:
    async def handler(context: Context) -> None:
        pass

    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    with pytest.raises(ValueError):
        instrument.command("VOLTage", Number(step=Step(1)), Number())(handler)
    with pytest.raises(ValueError):
        instrument.command("VOLTage?", Number(step=Step(1)))(handler)


def test_steps_need_a_query() -> None:
    assert Bench(1, Step(1), has_query=False).run("SOUR:VOLT UP")[1].startswith("-113,")
