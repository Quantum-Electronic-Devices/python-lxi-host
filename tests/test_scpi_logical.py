from collections.abc import Callable

import pytest
from loops import run_shared

from lxi_host.scpi import Context, Identity, Instrument, LogicalInstruments, Session

type Ask = Callable[[str], str | None]


@pytest.fixture
def instrument() -> Instrument:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    channels = LogicalInstruments(instrument, ["CH1", "Ch2", "CH3"])

    @instrument.command("SELected?")
    async def selected(context: Context) -> int:
        return channels.get_selected(context)

    @instrument.command("*RST")
    async def reset(context: Context) -> None:
        pass

    return instrument


@pytest.fixture
def ask(instrument: Instrument) -> Ask:
    session = Session(instrument)
    return lambda message: run_shared(session.execute(message))


def errors(ask: Ask) -> str | None:
    return ask(":SYST:ERR:CODE:ALL?")


def test_selection(instrument: Instrument, ask: Ask) -> None:
    assert ask("INST?;:INST:NSEL?;:SEL?") == "CH1;1;1"
    assert ask("INST ch2;:INST:SEL?;NSEL?;:SEL?") == "CH2;2;2"
    assert ask("INST:NSEL 3;SEL?;:SEL?") == "CH3;3"
    # Other clients are not affected
    assert run_shared(Session(instrument).execute("SEL?")) == "1"
    assert ask("*RST;SEL?") == "1"


@pytest.mark.parametrize(
    "command, number",
    [
        ("INST CH4", -292),
        ("INST:NSEL 4", -222),
        ("INST:NSEL 0", -222),
        ("INST:DEF CH2,1", -293),
        ("INST:DEF OTHER,4", -222),
        ("INST:DEF? OTHER", -292),
        ("INST:DEL OTHER", -292),
        ("INST:DEL CH2", -221),
        ("INST:DEF USED,2;:INST USED;:INST:DEL USED", -221),
    ],
)
def test_wrong_selection(ask: Ask, command: str, number: int) -> None:
    ask(command)
    assert errors(ask) == str(number)


def test_names(ask: Ask) -> None:
    ask("INST:DEF LOAD,2;DEF FAN,3;DEF FAN,1")
    assert ask("INST:CAT?") == '"CH1","CH2","CH3","LOAD","FAN"'
    assert ask("INST:CAT:FULL?") == '"CH1",1,"CH2",2,"CH3",3,"LOAD",2,"FAN",1'
    assert ask("INST LOAD;:SEL?;:INST:SEL?;DEF? FAN") == "2;LOAD;1"
    # The selected name stays
    ask("INST:DEL:ALL")
    assert ask("INST:CAT?") == '"CH1","CH2","CH3","LOAD"'
    ask("INST CH1;:INST:DEL LOAD")
    assert ask("INST:CAT?;:SYST:ERR:COUN?") == '"CH1","CH2","CH3";0'


def test_number_of_names_is_limited(ask: Ask) -> None:
    for number in range(101):
        ask(f"INST:DEF N{number},1")
    assert errors(ask) == "-291"


@pytest.mark.parametrize("names", [[], ["CH1", "ch1"]])
def test_names_of_the_program(names: list[str]) -> None:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    with pytest.raises(ValueError, match="its own name"):
        LogicalInstruments(instrument, names)


def test_selection_during_a_lock(instrument: Instrument, ask: Ask) -> None:
    """Each client selects for itself, so the lock of another one doesn't matter."""
    instrument.add_lock_commands()
    owner = Session(instrument)
    run_shared(owner.execute("SYST:LOCK:REQ?"))
    assert ask("INST CH2;:SEL?;:INST:NSEL 3;:SEL?") == "2;3"
