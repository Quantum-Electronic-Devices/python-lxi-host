import pytest
from loops import run_shared

from lxi_host.scpi import (
    Boolean,
    Choice,
    Context,
    Identity,
    Instrument,
    Number,
    Numbers,
    ScpiError,
    Session,
    Word,
    add_format_commands,
)


class Settings:
    def __init__(self, count: int = 10, memories: dict[int, str] | None = None) -> None:
        self.changes: list[tuple[str | int, Word | float]] = []
        self.values: dict[str | int, Word | float] = {
            "voltage": 1.5,
            "mode": Word("FIXed"),
            1: True,
            2: False,
        }
        self.instrument = instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))

        def add(pattern: str, parameter: Boolean | Choice | Number, name: str | None) -> None:
            @instrument.command(pattern, parameter)
            async def change(context: Context, value: Word | float) -> None:
                if value == 3:
                    raise ScpiError(-221)
                self.changes.append((name or context.suffixes[0], value))
                self.values[name or context.suffixes[0]] = value

            @instrument.command(f"{pattern}?")
            async def get(context: Context) -> Word | float:
                return self.values[name or context.suffixes[0]]

        add("SOURce:VOLTage", Number("V", 0, 5), "voltage")
        add("SOURce:MODE", Choice("FIXed", "SWEep"), "mode")
        add("OUTPut#[:STATe]", Boolean(), None)
        instrument.add_memory_commands(
            ["SOURce:MODE", "SOUR:VOLTage", "OUTPut1", ":OUTPut2:STATe"], count, memories
        )
        self.session = Session(instrument)

    def ask(self, message: str) -> str | None:
        return run_shared(self.session.execute(message))


@pytest.fixture
def settings() -> Settings:
    return Settings()


def test_learn(settings: Settings) -> None:
    text = settings.ask("*LRN?")
    assert text == ":SOURCE:MODE FIX;:SOUR:VOLTAGE 1.5;:OUTPUT1 1;:OUTPUT2:STATE 0"
    settings.ask("SOUR:VOLT 2;MODE SWE;:OUTP2 ON")
    settings.changes.clear()
    settings.ask(text)
    assert settings.changes == [("mode", "FIXed"), ("voltage", 1.5), (1, True), (2, False)]


def test_save_and_recall(settings: Settings) -> None:
    settings.ask("*SAV 0;SOUR:VOLT 2;*SAV 9.4;:SOUR:VOLT 4;MODE SWE;*RCL 0")
    assert settings.ask("SOUR:VOLT?;MODE?") == "1.5;FIX"
    assert settings.ask("*RCL 9;SOUR:VOLT?;:SYST:ERR:COUN?") == "2.0;0"


@pytest.mark.parametrize(
    "message, number",
    [
        ("*RCL 1", -221),
        ("*SAV 1;*SDS 1;*SDS 1;*RCL 1", -221),
        ("*SAV 10", -222),
        ("*RCL -1", -222),
        ("*SDS 10", -222),
        ("MEM:STAT:DEF NAME,10", -222),
        ("MEM:STAT:DEF? NAME", -292),
    ],
)
def test_wrong_memories(settings: Settings, message: str, number: int) -> None:
    settings.ask(message)
    assert settings.ask("SYST:ERR:CODE:ALL?") == str(number)


def test_own_memories() -> None:
    memories = {0: ":SOUR:VOLT 3;:WRONG 1;:SOUR:VOLT 9;:SOUR:MODE SWE"}
    settings = Settings(count=1, memories=memories)
    # What can't be restored is an error, but the rest is
    settings.ask("*RCL 0")
    assert settings.changes == [("mode", "SWEep")]
    assert settings.ask("SYST:ERR:CODE:ALL?;:MEM:NST?") == "-221,-113,-222;1"
    settings.ask("*SAV 0")
    assert memories[0].startswith(":SOURCE:MODE SWE;")


def test_names(settings: Settings) -> None:
    assert settings.ask("MEM:STAT:CAT?") == '""'
    settings.ask("MEM:STAT:DEF START,3;DEF stop,4;DEF START,5")
    assert settings.ask("MEM:STAT:CAT?;DEF? start") == '"START","STOP";5'
    for number in range(98):
        settings.ask(f"MEM:STAT:DEF N{number},1")
    settings.ask("MEM:STAT:DEF N0,2;DEF MORE,1")
    assert settings.ask("SYST:ERR:CODE:ALL?") == "-291"


def test_lists_of_numbers() -> None:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    add_format_commands(instrument)
    trace = [1.0, 2.0]

    @instrument.command("TRACe", Numbers())
    async def set_trace(context: Context, values: list[float]) -> None:
        trace[:] = values

    @instrument.command("TRACe?")
    async def get_trace(context: Context) -> str | bytes:
        return context.format.encode(trace)

    memories: dict[int, str] = {}
    instrument.add_memory_commands(["TRACe"], memories=memories)
    # The saved text does not depend on the format that the client has chosen
    run_shared(Session(instrument).execute("FORM REAL,64;*SAV 0;:TRAC 5;*RCL 0"))
    assert memories == {0: ":TRACE 1.0,2.0"}
    assert trace == [1, 2]


@pytest.mark.parametrize("header", ["SOURce:CURRent", "SOURce", "*IDN"])
def test_settings_without_a_command(settings: Settings, header: str) -> None:
    with pytest.raises(ValueError, match="There is no command"):
        settings.instrument.add_memory_commands([header])


def test_syntax(settings: Settings) -> None:
    assert settings.ask("SYST:HELP:SYNT? '*RCL'") == '"*RCL <numeric_value>"'
