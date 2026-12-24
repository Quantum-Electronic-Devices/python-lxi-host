import pytest
from loops import run_shared

from lxi_host.scpi import (
    Block,
    Boolean,
    ChannelList,
    Choice,
    Context,
    Identity,
    Instrument,
    Number,
    Numbers,
    NumericList,
    Session,
    Text,
)
from lxi_host.scpi.parameters import Parameter


async def _do_nothing(context: Context, *values: object) -> int:
    return 0


def _ask(message: str, *commands: tuple[str, *tuple[Parameter, ...]]) -> str:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    for pattern, *parameters in commands:
        instrument.command(pattern, *parameters)(_do_nothing)
    answer = run_shared(Session(instrument).execute(message))
    assert answer is not None
    return answer


def _get_headers(*commands: tuple[str, *tuple[Parameter, ...]]) -> list[str]:
    answer = _ask("SYST:HELP:HEAD?", *commands)
    digits = int(answer[1])
    data = answer[2 + digits :]
    assert int(answer[2 : 2 + digits]) == len(data)
    return data.splitlines()


def test_headers_of_the_library() -> None:
    headers = _get_headers()
    assert ":SYSTem:HELP:HEADers?/qonly/" in headers
    assert ":SYSTem:ERRor[:NEXT]?/qonly/" in headers
    assert ":STATus:OPERation:ENABle" in headers
    assert ":STATus:PRESet/nquery/" in headers
    assert "*ESE" in headers
    assert "*OPC/nquery/" in headers
    assert "*OPC?/qonly/" in headers
    assert len(headers) == len(set(headers))


def test_headers_of_the_program() -> None:
    headers = _get_headers(
        ("[SOURce:]VOLTage", Number()), ("VOLTage?",), ("OUTPut#[:STATe]", Boolean())
    )
    assert "[:SOURce]:VOLTage" in headers
    assert ":OUTPut{?:?}[:STATe]/nquery/" in headers
    assert not any(header.startswith(":VOLTage") for header in headers)


@pytest.mark.parametrize(
    "header, syntax",
    [
        ("*IDN?", "*IDN?"),
        ("BETA:DELT", ":BETA[:GAMMa]:DELTa[1] ON|OFF|TRIGger"),
        (" :beta:gamma:delta2", ":BETA[:GAMMa]:DELTa2 ON|OFF|TRIGger"),
        ("DATA", ":DATA <string>,<block>[,<numeric_value>[,<Boolean>]]"),
        ("LIST?", ":LIST? [<channel_list>[,<numeric_list>]]"),
        ("TRAC", ":TRACe <string>,<numeric_value>{,<numeric_value>}"),
        ("BETA", ""),
        ("", ""),
        ("*NO", ""),
    ],
)
def test_syntax(header: str, syntax: str) -> None:
    answer = _ask(
        f"SYST:HELP:SYNT? '{header}';:SYST:ERR:COUN?",
        ("BETA[:GAMMa]:DELTa#", Choice("ON", "OFF", "TRIGger")),
        ("DATA", Text(), Block(), Number(optional=True), Boolean(optional=True)),
        ("TRACe", Text(), Numbers()),
        ("LIST?", ChannelList(range(1, 5), optional=True), NumericList(1, 2, optional=True)),
    )
    assert answer == f'"{syntax}";0'


def test_syntax_of_all_commands() -> None:
    for header in _get_headers():
        name = header.partition("/")[0].replace("[", "").replace("]", "")
        assert _ask(f"SYST:HELP:SYNT? '{name}'") != '""'


def test_syntax_of_paths() -> None:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    ChannelList(range(1, 5)).add_path_commands(instrument)
    session = Session(instrument)
    answer = run_shared(session.execute("SYST:HELP:SYNT? 'ROUT:PATH:DEF'"))
    assert answer == '":ROUTe:PATH[:DEFine] <name>,<channel_list>"'
