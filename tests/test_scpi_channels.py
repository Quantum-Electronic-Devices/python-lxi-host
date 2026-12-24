import pytest
from loops import run_shared

from lxi_host.scpi import ChannelList, Context, Identity, Instrument, ScpiError, Session

SWITCH = ChannelList(range(1, 11))
MATRIX = ChannelList(range(1, 3), range(1, 9))
MODULES = {1: SWITCH, 20: MATRIX, 30: ChannelList(range(20_000))}


@pytest.mark.parametrize(
    ("text", "channels"),
    [
        ("(@1)", [1]),
        ("(@)", []),
        ("(@ )", []),
        ("(@+1.0:20E-1)", [1, 2]),
        ("(@1,3,4:6)", [1, 3, 4, 5, 6]),
        ("( @ 1 , 03 : 4 )", [1, 3, 4]),
        ("(@5:3)", [5, 4, 3]),
        ("(@3:1,10)", [3, 2, 1, 10]),
        ("(@2:2,2)", [2, 2]),
    ],
)
def test_channels(text: str, channels: list[int]) -> None:
    assert SWITCH.parse(text) == channels


@pytest.mark.parametrize(
    ("text", "channels"),
    [
        ("(@2!8)", [(2, 8)]),
        ("(@1!1:2!3)", [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2), (2, 3)]),
        ("(@1!3:2!1)", [(1, 3), (1, 2), (1, 1), (2, 3), (2, 2), (2, 1)]),
    ],
)
def test_channels_with_two_dimensions(text: str, channels: list[tuple[int, int]]) -> None:
    assert MATRIX.parse(text) == channels


@pytest.mark.parametrize(
    ("text", "channels"),
    [
        ("(@1(3))", [(1, 3)]),
        ("(@1(2:1, 5), 20 ( 1!7:1!8 ))", [(1, 2), (1, 1), (1, 5), (20, 1, 7), (20, 1, 8)]),
        ("(@)", []),
    ],
)
def test_channels_of_modules(text: str, channels: list[tuple[int, ...]]) -> None:
    assert ChannelList(modules=MODULES).parse(text) == channels


def test_channels_with_gaps() -> None:
    assert ChannelList(range(10, 50, 10)).parse("(@10,40:20)") == [10, 40, 30, 20]


@pytest.mark.parametrize(
    ("parameter", "text", "error"),
    [
        (SWITCH, "1", -104),
        (SWITCH, "(1)", -171),
        (SWITCH, "(@1,)", -171),
        (SWITCH, "(@1:)", -171),
        (SWITCH, "(@1:2:3)", -171),
        (SWITCH, "(@1V)", -171),
        (SWITCH, "(@-1)", -222),
        (SWITCH, "(@(1))", -171),
        (SWITCH, "(@1)2)", -171),
        (SWITCH, "(@1!1)", -171),
        (SWITCH, "(@" + "1" * 5000 + ")", -171),
        (SWITCH, "(@0)", -222),
        (SWITCH, "(@INPUTS)", -292),
        (SWITCH, "(@1:11)", -222),
        (MATRIX, "(@1)", -171),
        (MATRIX, "(@1!1:2)", -171),
        (MATRIX, "(@3!1)", -222),
        (SWITCH, "(@1(1))", -171),
        (ChannelList(modules=MODULES), "(@1)", -171),
        (ChannelList(modules=MODULES), "(@1())", -171),
        (ChannelList(modules=MODULES), "(@(1))", -171),
        (ChannelList(modules=MODULES), "(@1(1)", -171),
        (ChannelList(modules=MODULES), "(@1((1)))", -171),
        (ChannelList(modules=MODULES), "(@1V(1))", -171),
        (ChannelList(modules=MODULES), "(@1(1)2)", -171),
        (ChannelList(modules=MODULES), "(@2(1))", -222),
        (ChannelList(modules=MODULES), "(@1(11))", -222),
        (ChannelList(modules=MODULES), "(@RELAYS(1))", -292),
        (ChannelList(modules=MODULES), "(@30(0:5999),30(0:5999))", -223),
        (SWITCH, "(@" + ",".join(["1:10"] * 1001) + ")", -223),
        (ChannelList(range(10**9)), "(@0:999999999)", -223),
    ],
)
def test_wrong_channels(parameter: ChannelList, text: str, error: int) -> None:
    with pytest.raises(ScpiError) as caught:
        parameter.parse(text)
    assert caught.value.number == error


def test_instrument_without_channels() -> None:
    with pytest.raises(ValueError, match="required"):
        ChannelList()


def run(
    channels: ChannelList, *messages: str
) -> tuple[list[str | None], list[int], list[list[int | tuple[int, ...]]]]:
    """Send messages from different clients. Return the answers, the first errors and the calls."""
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    channels.add_path_commands(instrument)
    channels.add_module_commands(instrument)
    calls = []

    @instrument.command("ROUTe:CLOSe", channels)
    async def close(context: Context, channels: list[int | tuple[int, ...]]) -> None:
        calls.append(channels)

    answers, errors = [], []
    for message in messages:
        session = Session(instrument)
        answers.append(run_shared(session.execute(message)))
        errors.append(int(session.errors.pop().split(",")[0]))
    return answers, errors, calls


def test_paths() -> None:
    answers, errors, calls = run(
        ChannelList(range(1, 9)),
        "ROUT:PATH:CAT?",
        "ROUT:PATH INPUTS,(@4:2)",
        "ROUT:PATH:DEF More,(@Inputs, 8)",
        # The other path keeps the channels that it got before
        "ROUT:PATH inputs,(@1)",
        "ROUT:CLOS (@INPUTS,5, more )",
        "ROUT:PATH:CAT?;:ROUT:PATH? MORE;PATH? INPUTS",
        "ROUT:PATH:DEL MORE;CAT?",
        "ROUT:CLOS (@MORE)",
        "ROUT:PATH:DEL:ALL;:ROUT:PATH:CAT?",
    )
    assert errors == [0] * 7 + [-292, 0]
    assert calls == [[1, 5, 4, 3, 2, 8]]
    assert [answer for answer in answers if answer] == [
        '""',
        '"INPUTS","MORE";#210(@4,3,2,8);#14(@1)',
        '"INPUTS"',
        '""',
    ]


def test_paths_with_two_dimensions() -> None:
    answers, _, calls = run(
        ChannelList(range(1, 3), range(1, 9)),
        "ROUT:PATH ROWS,(@1!1:2!2);PATH? ROWS",
        "ROUT:CLOS (@ROWS)",
    )
    assert answers[0] == "#218(@1!1,1!2,2!1,2!2)"
    assert calls == [[(1, 1), (1, 2), (2, 1), (2, 2)]]


def test_names_of_modules() -> None:
    answers, errors, calls = run(
        ChannelList(modules=MODULES),
        "ROUT:MOD:DEF Relays,1;DEF MATRIX,20;CAT?",
        "ROUT:MOD? MATRIX;PATH ALL,(@RELAYS(1:2),MATRIX(2!8));PATH? ALL",
        "ROUT:MOD:DEL RELAYS;CAT?",
        # The path has the number of the module
        "ROUT:CLOS (@ALL)",
        "ROUT:CLOS (@RELAYS(1))",
        "ROUT:MOD:DEL:ALL;:ROUT:MOD:CAT?",
    )
    assert errors == [0, 0, 0, 0, -292, 0]
    assert calls == [[(1, 1), (1, 2), (20, 2, 8)]]
    assert [answer for answer in answers if answer] == [
        '"RELAYS","MATRIX"',
        "20;#220(@1(1),1(2),20(2!8))",
        '"MATRIX"',
        '""',
    ]


@pytest.mark.parametrize(
    ("message", "error"),
    [
        ("ROUT:PATH 1,(@1)", -104),
        ('ROUT:PATH "A",(@1)', -104),
        ("ROUT:PATH ABCDEFGHIJKLM,(@1)", -144),
        ("ROUT:PATH A,(@9)", -222),
        ("ROUT:PATH A,(@A)", -292),
        ("ROUT:PATH? A", -292),
        ("ROUT:PATH:DEL A", -292),
        ("ROUT:MOD A,2", -222),
        ("ROUT:MOD? A", -292),
        ("ROUT:PATH A,(@" + ",".join(["1:8"] * 1000) + ");:ROUT:CLOS (@A,A)", -223),
        (";".join(f":ROUT:PATH A{number},(@1)" for number in range(101)), -291),
    ],
)
def test_wrong_paths(message: str, error: int) -> None:
    _, errors, calls = run(ChannelList(range(1, 9)), message)
    assert errors == [error]
    assert calls == []


@pytest.mark.parametrize(
    "message", ["ROUT:MOD A,1;PATH A,(@1(1))", "ROUT:PATH A,(@1(1));MOD A,1;:ROUT:CLOS (@A)"]
)
def test_name_for_a_module_and_a_path(message: str) -> None:
    _, errors, _ = run(ChannelList(modules=MODULES), message)
    assert errors == [-293]
