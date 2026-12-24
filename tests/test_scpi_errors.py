import asyncio

import pytest
from loops import run_shared

from lxi_host.scpi import Context, Identity, Instrument, NumericList, ScpiError, Session


def run(*messages: str) -> str | None:
    session = Session(Instrument(Identity("Maker", "Model 1", "42", "1.0")))

    async def main() -> list[str | None]:
        return [await session.execute(message) for message in messages]

    return asyncio.run(main())[-1]


@pytest.mark.parametrize(
    "query, answer",
    [
        ("ALL?", '-113,"Undefined header;:A",-113,"Undefined header;:B";COUN? 0'),
        ("CODE?", "-113;COUN? 1"),
        ("CODE:ALL?", "-113,-113;COUN? 0"),
        ("COUN?", "2;COUN? 2"),
    ],
)
def test_queries(query: str, answer: str) -> None:
    answer, left = answer.split(";COUN? ")
    assert run("A", "B", f"SYST:ERR:{query};:SYST:ERR:COUN?") == f"{answer};{left}"


def test_empty_queue() -> None:
    assert run("SYST:ERR:ALL?;CODE?;COUN?;CODE:ALL?") == '0,"No error";0;0;0'


@pytest.mark.parametrize(
    "commands, enabled",
    [
        ("ENAB?", "(-32768:-900,-499:32767)"),
        ("ENAB (-123,225:227);ENAB?", "(-123,225:227)"),
        ("ENAB (1:5);ENAB:ADD (4:7,-3);DEL (2,6);LIST?", "(-3,1,3:5,7)"),
        ("ENAB ();ENAB?", "()"),
        ("ENAB (1);:STAT:PRES;:SYST:ERR:ENAB?", "(-32768:-900,-499:32767)"),
        ("ENAB (1);*RST;ENAB?", "(1)"),
        ("ENAB (1:32768);:SYST:ERR:CODE?", "-222"),
    ],
)
def test_enabled_errors(commands: str, enabled: str) -> None:
    async def reset(context: Context) -> None:
        pass

    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    instrument.command("*RST")(reset)
    assert run_shared(Session(instrument).execute(f"SYST:ERR:{commands}")) == enabled


def test_disabled_errors_still_set_the_event_register() -> None:
    assert run("*CLS;:SYST:ERR:ENAB:DEL (-113)", "NOPE", "SYST:ERR:COUN?;*ESR?") == "0;32"


def test_completion_as_an_event_in_the_queue() -> None:
    assert run("*CLS;*OPC;*ESR?;:SYST:ERR:COUN?") == "1;0"
    message = "*CLS;:SYST:ERR:ENAB:ADD (-800);*OPC;*ESR?;:SYST:ERR?"
    assert run(message) == '1;-800,"Operation complete"'


@pytest.mark.parametrize(
    "text, ranges",
    [
        ("(-1.5,2:4)", [(-1.5, -1.5), (2, 4)]),
        ("( 1E1 : 20 , 5 )", [(10, 20), (5, 5)]),
        ("( )", []),
    ],
)
def test_numeric_lists(text: str, ranges: list[tuple[float, float]]) -> None:
    assert NumericList().parse(text) == ranges


@pytest.mark.parametrize(
    "text, number",
    [
        ("1", -104),
        ("(1", -171),
        ("((1))", -171),
        ("(1,)", -171),
        ("(1:)", -171),
        ("(1:2:3)", -171),
        ("(2:1)", -171),
        ("(1V)", -138),
        ("(0)", -222),
        ("(1:11)", -222),
    ],
)
def test_wrong_numeric_lists(text: str, number: int) -> None:
    with pytest.raises(ScpiError) as info:
        NumericList(minimum=1, maximum=10).parse(text)
    assert info.value.number == number
