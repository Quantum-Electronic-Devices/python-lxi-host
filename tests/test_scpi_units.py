import asyncio
import math

import pytest

from lxi_host.scpi import (
    Choice,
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

    def __init__(self):
        self.instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
        self.values = {}
        self.add("POWer", Number("W", 0, 5, default=1, step=Step(0.5)), value=1.0)
        self.add("TEMPerature", Number("CEL", 0, 50), value=25.0)
        self.add("FREQuency", Number("HZ", 0), value=50.0)
        self.add("LIST", Numbers("W", 0, 5), value=[1.0, 0.1])
        self.add("RAMP", Number("W"), Number("S"), Number(optional=True), value=(0.001, 60, 3))
        self.add("RANGe", Choice("LOW", "HIGH"), Number("W"), value=("LOW", 1))
        self.instrument.command("*RST")(self.reset)
        self.instrument.command("MEASure:POWer?")(self.measure)
        self.session = Session(self.instrument)

    def add(self, name, *parameters, value):
        self.values[name] = value

        @self.instrument.command(name, *parameters)
        async def set_value(context, *values):
            self.values[name] = values if len(values) > 1 else values[0]

        @self.instrument.command(f"{name}?")
        async def get_value(context):
            return self.values[name]

    async def reset(self, context):
        pass

    async def measure(self, context):
        return context.units.convert(0.01, "W")

    def ask(self, message):
        return asyncio.run(self.session.execute(message))

    @property
    def errors(self):
        return self.ask(":SYST:ERR:CODE:ALL?")


@pytest.fixture
def bench():
    bench = Bench()
    bench.instrument.add_unit_commands("W", "CEL", "S")
    return bench


def test_choose_unit(bench):
    assert bench.ask("UNIT:POW?;TEMP?;TIME?") == "W;CEL;SEC"
    assert bench.ask("UNIT:POW DBM;TEMP F;TIME MINUTE;:UNIT:POW?;TEMP?;TIME?") == "DBM;FAR;MIN"
    assert bench.ask("UNIT:TEMP C;TEMP?;:UNIT:POW WATT;POW?") == "CEL;W"
    assert bench.ask("UNIT:POW DBV") is None
    assert bench.errors == "-141"


def test_setting(bench):
    assert bench.ask("UNIT:POW DBM;TEMP K;:POW?;TEMP?;FREQ?") == "30.0;298.15;50.0"
    assert bench.ask("POW 20;TEMP 300;FREQ 60") is None
    assert bench.values["POWer"] == pytest.approx(0.1)
    assert bench.values["TEMPerature"] == 26.85
    assert bench.values["FREQuency"] == 60
    assert bench.ask("POW 2 W;POW?") == "33.0102999566398"
    assert bench.ask("POW #H14;POW?") == "20.0"
    assert bench.errors == "0"


def test_limits(bench):
    assert (
        bench.ask("UNIT:POW DBM;:POW? MIN;:POW? MAX;:POW? DEF") == "-9.9E+37;36.9897000433602;30.0"
    )
    # A client can send back what it has read
    assert bench.ask("POW 36.9897000433602") is None
    assert bench.values["POWer"] == 5
    bench.ask("POW -9.9E+37")
    assert bench.values["POWer"] == 0
    bench.ask("POW MAX")
    assert bench.values["POWer"] == 5
    assert bench.errors == "0"
    bench.ask("POW 37")
    assert bench.errors == "-222"


def test_calculation(bench):
    bench.ask("UNIT:POW DBM;:POW (DEF-10)")
    assert bench.values["POWer"] == pytest.approx(0.1)


def test_steps(bench):
    """The steps are in the unit of the program, because 0.5 W is no fixed number of dB."""
    bench.ask("UNIT:POW DBM;:POW UP")
    assert bench.values["POWer"] == 1.5
    assert bench.ask("POW:STEP?") == "0.5"
    bench.ask("POW:STEP 0.25;:POW DOWN")
    assert bench.values["POWer"] == 1.25


def test_several_parameters(bench):
    assert bench.ask("UNIT:POW DBM;TIME MIN;:RAMP?;:RANG?") == "0.0,1.0,3;LOW,30.0"
    bench.ask("RAMP 10,2")
    assert bench.values["RAMP"] == (0.01, 120)
    assert bench.ask("RAMP?") == "10.0,2.0"
    # An answer with other values than the setting is left alone
    bench.values["RAMP"] = 0.001
    assert bench.ask("RAMP?") == "0.001"


def test_lists(bench):
    add_format_commands(bench.instrument)
    assert bench.ask("UNIT:POW DBM;:LIST?") == "30.0,20.0"
    bench.ask("LIST 10,1 W")
    assert bench.values["LIST"] == [0.01, 1]
    bench.ask("FORM INT,8;:LIST #12\x0a\x14")
    assert bench.values["LIST"] == [pytest.approx(0.01), pytest.approx(0.1)]
    bench.ask("LIST #11\x7f")
    assert bench.errors == "-222"


def test_other_query(bench):
    assert bench.ask("MEAS:POW?;:UNIT:POW DBM;:MEAS:POW?") == "0.01;10.0"


@pytest.mark.parametrize(
    ("value", "answer"), [(0, "-9.9E+37"), (-1, "9.91E+37"), (math.inf, "9.9E+37")]
)
def test_no_number_in_db(bench, value, answer):
    bench.values["POWer"] = value
    assert bench.ask("UNIT:POW DBM;:POW?") == answer


def test_reset(bench):
    assert bench.ask("UNIT:POW DBM;*RST;:UNIT:POW?;:POW?") == "W;1.0"


def test_clients_are_independent(bench):
    bench.ask("UNIT:POW DBM")
    assert asyncio.run(Session(bench.instrument).execute("POW?")) == "1.0"


def test_default_unit():
    """The unit for the clients can be another one than the unit of the parameters."""
    bench = Bench()
    bench.instrument.add_unit_commands("dBm")
    assert bench.ask("UNIT:POW?;:POW?;:POW 20;:POW?") == "DBM;30.0;20.0"
    assert bench.values["POWer"] == pytest.approx(0.1)
    # There is no command for the temperature, so nothing changes
    assert bench.ask("TEMP?") == "25.0"


@pytest.mark.parametrize("units", [["HZ"], ["W", "DBM"]])
def test_wrong_units(units):
    with pytest.raises(ValueError, match="convert|same quantity"):
        Bench().instrument.add_unit_commands(*units)


def test_saved_settings(bench):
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
