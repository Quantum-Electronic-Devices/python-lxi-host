from collections.abc import Callable

import pytest
from loops import run_shared

from lxi_host.scpi import Block, Context, Identity, Instrument, Number, Session, Text

type Ask = Callable[[str], str | None]
type Calls = list[tuple[bytes | float | str, ...]]


@pytest.fixture
def calls() -> Calls:
    return []


@pytest.fixture
def ask(calls: Calls) -> Ask:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))

    def add(pattern: str, *parameters: Block | Number | Text) -> None:
        @instrument.command(pattern, *parameters)
        async def handler(context: Context, *values: bytes | float | str) -> int:
            calls.append((pattern, *values))
            return len(calls)

    add("VOLTage", Number(), Number(optional=True))
    add("SOURce:FREQuency", Number())
    add("COUNt?")
    add("DATA", Text(), Block())
    add("*RST")
    session = Session(instrument)
    return lambda message: run_shared(session.execute(message))


def errors(ask: Ask) -> str | None:
    return ask(":SYST:ERR:CODE:ALL?")


def test_macros_have_to_be_enabled(ask: Ask, calls: Calls) -> None:
    assert ask("*DMC 'HOME','VOLT 0';*EMC?") == "0"
    ask("HOME")
    assert errors(ask) == "-113"
    assert ask("*EMC 2;HOME;*EMC?;*RST;*EMC?") == "1;0"
    ask("HOME")
    assert errors(ask) == "-113"
    assert calls == [("VOLTage", 0), ("*RST",)]


def test_several_commands_and_answers(ask: Ask, calls: Calls) -> None:
    ask("*EMC 1;*DMC ' :Sour:Test',#219VOLT 1;:SOUR:FREQ 2;*DMC 'COUNT2?','COUN?;COUN?'")
    # The commands of a macro start at the root, and the ones after it at the level of its label
    assert ask("SOUR:TEST;FREQ 3;:COUNT2?;COUN?") == "4;5;6"
    assert calls[:3] == [("VOLTage", 1), ("SOURce:FREQuency", 2), ("SOURce:FREQuency", 3)]


def test_parameters(ask: Ask, calls: Calls) -> None:
    ask("*EMC 1;*DMC 'BOTH','VOLT $2,$1;:SOUR:FREQ $1;:DATA \"$1\",#12$2'")
    ask("BOTH 1E3,#HF")
    assert calls == [("VOLTage", 15, 1000), ("SOURce:FREQuency", 1000), ("DATA", "$1", b"$2")]


@pytest.mark.parametrize("parameters, number", [("1", -109), ("1,2,3", -108)])
def test_wrong_number_of_parameters(ask: Ask, calls: Calls, parameters: str, number: int) -> None:
    ask("*EMC 1;*DMC 'BOTH','VOLT $2,$1'")
    ask(f"BOTH {parameters}")
    assert errors(ask) == str(number)
    assert calls == []


def test_macro_with_the_name_of_a_command(ask: Ask, calls: Calls) -> None:
    ask("*DMC 'VOLT','*EMC 0;VOLT $1,5;*EMC 1';*EMC 1;VOLT 2;VOLT 3")
    assert calls == [("VOLTage", 2, 5), ("VOLTage", 3, 5)]


@pytest.mark.parametrize("body", ["AGAIN", "COUN?;AGAIN;AGAIN", ""])
def test_recursion_ends(ask: Ask, body: str) -> None:
    ask(f"*EMC 1;*DMC 'AGAIN','{body}'")
    ask("AGAIN;" * 101 + "VOLT 1")
    assert errors(ask) == "-276"


def test_list_of_macros(ask: Ask) -> None:
    assert ask("*LMC?") == '""'
    ask("*DMC 'HOME','VOLT 0';*DMC 'SOUR:TEST?',#17VOLT \xff1")
    assert ask("*LMC?") == '"HOME","SOUR:TEST?"'
    assert ask("*GMC? ':home';*GMC? 'SOUR:TEST?';*GMC? 'NONE'") == "#16VOLT 0;#17VOLT \xff1;#10"
    ask("*RMC ' :HOME'")
    assert ask("*LMC?") == '"SOUR:TEST?"'
    assert ask("*PMC;*LMC?") == '""'


@pytest.mark.parametrize(
    "command, number",
    [
        ("*DMC '*HOME','VOLT 0'", -273),
        ("*DMC '','VOLT 0'", -273),
        ("*DMC 'HOME POS','VOLT 0'", -273),
        ("*DMC 'SOUR:THIRTEENCHARS?','VOLT 0'", -273),
        ("*DMC 'USED','VOLT 0'", -277),
        ("*DMC 'LONG','" + "VOLT 0;" * 600 + "'", -275),
        ("*RMC 'HOME'", -278),
        ("*DMC 'HOME',VOLT", -104),
        ("*EMC 32768", -222),
    ],
)
def test_wrong_definitions(ask: Ask, command: str, number: int) -> None:
    ask("*DMC 'USED','VOLT 1'")
    ask(command)
    assert errors(ask) == str(number)


def test_too_many_macros(ask: Ask) -> None:
    for number in range(101):
        ask(f"*DMC 'M{number}','VOLT 0'")
    assert errors(ask) == "-270"
