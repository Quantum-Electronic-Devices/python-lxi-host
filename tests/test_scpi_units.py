import math
from decimal import Decimal

import pytest
from loops import run_shared

from lxi_host.scpi import (
    Choice,
    Context,
    Identity,
    Instrument,
    Number,
    Numbers,
    Session,
    Step,
    add_format_commands,
)


class Bench:
    """An instrument that keeps its settings, and one client of it."""

    def __init__(self, impedance: float | None = None) -> None:
        identity = Identity("Maker", "Model 1", "42", "1.0")
        self.instrument = Instrument(identity, impedance=impedance)
        self.values: dict[str, object] = {}
        self.add("POWer", Number("W", 0, 5, default=1, step=Step(0.5)), value=1.0)
        self.add("TEMPerature", Number("CEL", 0, 50), value=25.0)
        self.add("FREQuency", Number("HZ", 0), value=50.0)
        self.add("LIST", Numbers("W", 0, 5), value=[1.0, 0.1])
        self.add("RAMP", Number("W"), Number("S"), Number(optional=True), value=(0.001, 60, 3))
        self.add("RANGe", Choice("LOW", "HIGH"), Number("W"), value=("LOW", 1))
        self.instrument.command("*RST")(self.reset)
        self.instrument.command("MEASure:POWer?")(self.measure)
        self.session = Session(self.instrument)

    def add(
        self,
        name: str,
        *parameters: Choice | Number | Numbers,
        value: object,
    ) -> None:
        self.values[name] = value

        @self.instrument.command(name, *parameters)
        async def set_value(context: Context, *values: float | list[float]) -> None:
            self.values[name] = values if len(values) > 1 else values[0]

        @self.instrument.command(f"{name}?")
        async def get_value(context: Context) -> object:
            return self.values[name]

    async def reset(self, context: Context) -> None:
        pass

    async def measure(self, context: Context) -> float | Decimal:
        return context.units.convert(0.01, "W")

    def ask(self, message: str) -> str | None:
        return run_shared(self.session.execute(message))

    @property
    def errors(self) -> str | None:
        return self.ask(":SYST:ERR:CODE:ALL?")


@pytest.fixture
def bench() -> Bench:
    bench = Bench()
    bench.instrument.add_unit_commands("W", "CEL", "S")
    return bench


def test_choose_unit(bench: Bench) -> None:
    assert bench.ask("UNIT:POW?;TEMP?;TIME?") == "W;CEL;SEC"
    assert bench.ask("UNIT:POW DBM;TEMP F;TIME MINUTE;:UNIT:POW?;TEMP?;TIME?") == "DBM;FAR;MIN"
    assert bench.ask("UNIT:TEMP C;TEMP?;:UNIT:POW WATT;POW?") == "CEL;W"
    assert bench.ask("UNIT:POW DBV") is None
    assert bench.errors == "-141"


def test_setting(bench: Bench) -> None:
    assert bench.ask("UNIT:POW DBM;TEMP K;:POW?;TEMP?;FREQ?") == "30.0;298.15;50.0"
    assert bench.ask("POW 20;TEMP 300;FREQ 60") is None
    assert bench.values["POWer"] == pytest.approx(0.1)
    assert bench.values["TEMPerature"] == 26.85
    assert bench.values["FREQuency"] == 60
    assert bench.ask("POW 2 W;POW?") == "33.0102999566398"
    assert bench.ask("POW #H14;POW?") == "20.0"
    assert bench.errors == "0"


def test_limits(bench: Bench) -> None:
    assert (
        bench.ask("UNIT:POW DBM;:POW? MIN;:POW? MAX;:POW? DEF") == "-9.9E+37;36.9897000433602;30.0"
    )
    # A client can send back what it has read
    assert bench.ask("POW 36.9897000433602") is None
    assert bench.values.get("POWer") == 5
    bench.ask("POW -9.9E+37")
    assert bench.values.get("POWer") == 0
    bench.ask("POW MAX")
    assert bench.values.get("POWer") == 5
    assert bench.errors == "0"
    bench.ask("POW 37")
    assert bench.errors == "-222"


def test_calculation(bench: Bench) -> None:
    bench.ask("UNIT:POW DBM;:POW (DEF-10)")
    assert bench.values["POWer"] == pytest.approx(0.1)


def test_steps(bench: Bench) -> None:
    """The steps are in the unit of the program, because 0.5 W is no fixed number of dB."""
    bench.ask("UNIT:POW DBM;:POW UP")
    assert bench.values["POWer"] == 1.5
    assert bench.ask("POW:STEP?") == "0.5"
    bench.ask("POW:STEP 0.25;:POW DOWN")
    assert bench.values["POWer"] == 1.25


def test_several_parameters(bench: Bench) -> None:
    assert bench.ask("UNIT:POW DBM;TIME MIN;:RAMP?;:RANG?") == "0.0,1.0,3;LOW,30.0"
    bench.ask("RAMP 10,2")
    assert bench.values["RAMP"] == (0.01, 120)
    assert bench.ask("RAMP?") == "10.0,2.0"
    # An answer with other values than the setting is left alone
    bench.values["RAMP"] = 0.001
    assert bench.ask("RAMP?") == "0.001"


def test_lists(bench: Bench) -> None:
    add_format_commands(bench.instrument)
    assert bench.ask("UNIT:POW DBM;:LIST?") == "30.0,20.0"
    bench.ask("LIST 10,1 W")
    assert bench.values["LIST"] == [0.01, 1]
    bench.ask("FORM INT,8;:LIST #12\x0a\x14")
    assert bench.values["LIST"] == [pytest.approx(0.01), pytest.approx(0.1)]
    bench.ask("LIST #11\x7f")
    assert bench.errors == "-222"


def test_other_query(bench: Bench) -> None:
    assert bench.ask("MEAS:POW?;:UNIT:POW DBM;:MEAS:POW?") == "0.01;10.0"


@pytest.mark.parametrize(
    ("value", "answer"), [(0, "-9.9E+37"), (-1, "9.91E+37"), (math.inf, "9.9E+37")]
)
def test_no_number_in_db(bench: Bench, value: float, answer: str) -> None:
    bench.values["POWer"] = value
    assert bench.ask("UNIT:POW DBM;:POW?") == answer


def test_reset(bench: Bench) -> None:
    assert bench.ask("UNIT:POW DBM;*RST;:UNIT:POW?;:POW?") == "W;1.0"


def test_clients_are_independent(bench: Bench) -> None:
    bench.ask("UNIT:POW DBM")
    assert run_shared(Session(bench.instrument).execute("POW?")) == "1.0"


def test_default_unit() -> None:
    """The unit for the clients can be another one than the unit of the parameters."""
    bench = Bench()
    bench.instrument.add_unit_commands("dBm")
    assert bench.ask("UNIT:POW?;:POW?;:POW 20;:POW?") == "DBM;30.0;20.0"
    assert bench.values["POWer"] == pytest.approx(0.1)
    # There is no command for the temperature, so nothing changes
    assert bench.ask("TEMP?") == "25.0"


@pytest.mark.parametrize("units", [["HZ"], ["W", "DBM"]])
def test_wrong_units(units: list[str]) -> None:
    with pytest.raises(ValueError, match="convert|same quantity"):
        Bench().instrument.add_unit_commands(*units)


def test_saved_settings(bench: Bench) -> None:
    """Another client can send the settings back, although it uses other units."""
    bench.instrument.add_memory_commands(["POWer", "FREQuency", "LIST"])
    settings = bench.ask("UNIT:POW DBM;*SAV 1;*LRN?")
    assert settings == ":POWER 1.0 W;:FREQUENCY 50.0;:LIST 1.0 W,0.1 W"
    bench.ask("POW 0;:LIST 0")
    bench.ask(settings)
    assert bench.values["POWer"] == 1
    assert bench.values["LIST"] == [1, 0.1]
    bench.ask("POW 0;*RCL 1")
    assert bench.values["POWer"] == 1
    assert bench.errors == "0"


@pytest.fixture
def matched_bench() -> Bench:
    """An instrument with an impedance."""
    bench = Bench(impedance=50)
    bench.add("VOLTage", Number("V", -10, 10), value=5.0)
    bench.instrument.add_unit_commands("W", "V")
    return bench


def test_power_as_voltage(matched_bench: Bench) -> None:
    ask = matched_bench.ask
    assert ask("POW 5 V;POW?;:VOLT 0.02 W;:VOLT?") == "0.5;1.0"
    assert ask("UNIT:POW VOLT;POW?;:UNIT:VOLT DBMW;VOLT?") == "V;DBM"
    assert ask("POW?;:VOLT?;:POW? MAX;:LIST?") == (
        "5.0;13.0102999566398;15.8113883008419;7.07106781186548,2.23606797749979"
    )
    ask("POW 10;:VOLT 30;:LIST 5,1 W")
    assert matched_bench.values["POWer"] == 2
    assert matched_bench.values["VOLTage"] == pytest.approx(math.sqrt(50))
    assert matched_bench.values["LIST"] == [0.5, 1]
    ask("POW (MAX/2)")
    assert matched_bench.values["POWer"] == pytest.approx(1.25)
    ask("POW 5E3 MV")
    assert matched_bench.values["POWer"] == 0.5
    assert matched_bench.errors == "0"


def test_change_the_impedance(matched_bench: Bench) -> None:
    matched_bench.instrument.impedance = 100
    matched_bench.ask("POW 5 V")
    assert matched_bench.values["POWer"] == 0.25


def test_block_as_voltage(matched_bench: Bench) -> None:
    add_format_commands(matched_bench.instrument)
    matched_bench.ask("UNIT:POW V;:FORM INT,8;:LIST #12\x05\x0a")
    assert matched_bench.values["LIST"] == [0.5, 2]


def test_negative_voltage(matched_bench: Bench) -> None:
    """It has no matching power."""
    matched_bench.ask("POW -5 V")
    assert matched_bench.errors == "-222"
    matched_bench.values["VOLTage"] = -5
    assert matched_bench.ask("UNIT:VOLT W;:VOLT?") == "9.91E+37"


def test_without_impedance(bench: Bench) -> None:
    bench.ask("POW 5 V")
    bench.ask("UNIT:POW V")
    assert bench.errors == "-131,-141"


@pytest.mark.parametrize("impedance", [0, -50, math.inf, math.nan])
def test_wrong_impedance(impedance: float) -> None:
    with pytest.raises(ValueError, match="positive"):
        Bench(impedance)


@pytest.fixture
def local_bench() -> Bench:
    bench = Bench()
    bench.add("SOURce#:POWer[:LEVel]", Number("W", 0, 5), value=1.0)
    bench.add("SOURce#:POWer:OFFSet:LEVel", Number("W"), value=0.001)
    bench.instrument.add_unit_commands("W")
    bench.instrument.add_local_unit_command("SOURce#:POWer", "DBM")
    bench.instrument.add_local_unit_command("SOURce#:POWer:OFFSet", "DBUW")
    return bench


def test_local_unit(local_bench: Bench) -> None:
    ask = local_bench.ask
    assert ask("SOUR:POW:UNIT?;OFFS:UNIT?") == "DBM;DBUW"
    # The more local unit comes first
    assert ask("SOUR:POW?;POW:LEV?;OFFS:LEV?;:POW?") == "30.0;30.0;30.0;1.0"
    assert ask("SOUR:POW? MAX") == "36.9897000433602"
    ask("SOUR:POW 20")
    assert local_bench.values["SOURce#:POWer[:LEVel]"] == pytest.approx(0.1)
    assert ask("SOUR:POW:UNIT W;:SOUR:POW?;POW:OFFS:LEV?") == "0.1;30.0"
    # UNIT:POWer doesn't change it, and *RST does
    assert ask("UNIT:POW DBW;:POW?;:SOUR:POW?") == "0.0;0.1"
    assert ask("*RST;:SOUR:POW:UNIT?;:UNIT:POW?") == "DBM;W"
    assert local_bench.errors == "0"


def test_local_unit_of_each_channel(local_bench: Bench) -> None:
    assert local_bench.ask("SOUR2:POW:UNIT W;:SOUR:POW?;:SOUR2:POW?") == "30.0;1.0"


def test_saved_settings_with_a_local_unit() -> None:
    bench = Bench()
    bench.instrument.add_local_unit_command("POWer", "DBM")
    bench.instrument.add_memory_commands(["POWer", "TEMPerature"])
    assert bench.ask("*LRN?") == ":POWER 1.0 W;:TEMPERATURE 25.0"


def test_wrong_local_unit() -> None:
    with pytest.raises(ValueError, match="convert"):
        Bench().instrument.add_local_unit_command("FREQuency", "HZ")
