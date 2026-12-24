import asyncio
import math
from decimal import Decimal

import pytest
from loops import run_shared

from lxi_host.scpi import (
    Boolean,
    ChannelList,
    Choice,
    Context,
    ErrorQueue,
    Identity,
    Instrument,
    Number,
    ScpiError,
    Session,
    Text,
    Word,
)
from lxi_host.scpi.parser import parse


@pytest.fixture
def instrument() -> Instrument:
    return Instrument(Identity("Maker", "Model 1", "42", "1.0"))


def record(
    instrument: Instrument, pattern: str, *parameters: Boolean | ChannelList | Number | Text
) -> list[tuple[bool | float | list[int] | str, ...]]:
    """Register a command that only notes how it was called."""
    calls = []

    @instrument.command(pattern, *parameters)
    async def handler(context: Context, *values: bool | float | list[int] | str) -> None:
        calls.append((*context.suffixes, *values))

    return calls


def run(instrument: Instrument, message: str, user: str | None = None) -> tuple[str | None, str]:
    """Send one message. Return the answer and the first error."""
    session = Session(instrument, user)
    return run_shared(session.execute(message)), session.errors.pop()


def error_number(answer_and_error: tuple[str | None, str]) -> int:
    return int(answer_and_error[1].split(",")[0])


def test_built_in_queries(instrument: Instrument) -> None:
    answer, error = run(instrument, ":syst:err?;VERS?;*IDN?\n")
    assert answer == '0,"No error";1999.0;Maker,Model 1,42,1.0'
    assert error == '0,"No error"'


@pytest.mark.parametrize("field", ["", "a,b", "a;b", "a\nb", "ä", "x" * 60])
def test_identity_rejects_what_breaks_the_answer(field: str) -> None:
    with pytest.raises(ValueError):
        Identity("Maker", field, "42", "1.0")


@pytest.mark.parametrize(
    ("header", "suffix"),
    [("OUTP", 1), ("outp2", 2), ("OUTPUT12:STAT", 12), (":OUTP:STATE", 1)],
)
def test_spellings_of_a_command(instrument: Instrument, header: str, suffix: int) -> None:
    calls = record(instrument, "OUTPut#[:STATe]", Boolean())
    assert run(instrument, f"{header} ON") == (None, '0,"No error"')
    assert calls == [(suffix, True)]


@pytest.mark.parametrize("header", ["OUTPU", "OUT", "OUTP:STA", "OUTP:STAT2", "OUTP?", "STAT"])
def test_wrong_spellings(instrument: Instrument, header: str) -> None:
    calls = record(instrument, "OUTPut#[:STATe]", Boolean())
    assert error_number(run(instrument, f"{header} ON")) == -113
    assert calls == []


def test_leading_part_can_be_optional(instrument: Instrument) -> None:
    calls = record(instrument, "[SOURce:]POWer", Number())
    run(instrument, "POW 1;:SOUR:POW 2;POW 3")
    assert calls == [(1,), (2,), (3,)]


def test_command_after_semicolon_continues_at_the_same_level(instrument: Instrument) -> None:
    start = record(instrument, "FREQuency:STARt", Number("Hz"))
    stop = record(instrument, "FREQuency:STOP", Number("Hz"))
    assert error_number(run(instrument, "FREQ:STAR 3 MHZ;*CLS;STOP 5 MHZ;:FREQ:STOP 6")) == 0
    assert (start, stop) == ([(3e6,)], [(5e6,), (6,)])
    assert error_number(run(instrument, "FREQ:STAR 3;FREQ:STOP 5")) == -113


def test_separators_inside_strings(instrument: Instrument) -> None:
    calls = record(instrument, "DISPlay:TEXT", Text(), Text())
    run(instrument, """DISP:TEXT "a;b, ""c"" 'd'",'it''s'""")
    assert calls == [("a;b, \"c\" 'd'", "it's")]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("1", 1),
        ("-1.5e1", -15),
        (".5", 0.5),
        ("20 mW", 0.02),
        ("20MW", 0.02),
        ("0.01 kw", 10),
        ("MIN", -20),
        ("maximum", 25),
        ("DEF", 3),
        ("1 e +1\0W", 10),
        ("0" * 300 + "1", 1),
        ("1E" + "0" * 5000 + "1", 10),
        ("0" * 5000 + "1", 1),
        ("-." + "0" * 5000 + "15E5002", -15),
        ("0" * 5000 + ".0", 0),
        ("1500e-0002", 15),
        ("#h0A", 10),
        ("#Q17", 15),
        ("#b101", 5),
        ("#H" + "0" * 200 + "1", 1),
    ],
)
def test_numbers(text: str, value: float) -> None:
    assert Number("W", minimum=-20, maximum=25, default=3).parse(text) == value


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("26", -222),
        ("-1", -222),
        ("1E32000", -222),
        ("1E-32000 W", 0),
        ("1E32001", -123),
        ("1E" + "9" * 5000, -123),
        ("1" * 256, -124),
        ("1 " + "W" * 13, -134),
        ("1 V", -131),
        ("1 XW", -131),
        ("DEF", -148),
        ("NAN", -148),
        ("'1'", -158),
        ("1.2.3", -120),
        ("#H1A", -222),
        ("#H" + "F" * 256, -124),
        ("#B12", -121),
        ("#H", -120),
        ("#X1", -120),
        ("INF", -148),
    ],
)
def test_wrong_numbers(instrument: Instrument, text: str, number: int) -> None:
    record(instrument, "POWer", Number("W", minimum=0, maximum=25))
    assert error_number(run(instrument, f"POW {text}")) == number


@pytest.mark.parametrize(
    ("unit", "text", "value"),
    [
        ("dBm", "3", 3),
        ("dBm", "-3 DBM", -3),
        ("dBm", "3 DBMW", 3),
        ("dBmW", "3 DBM", 3),
        ("dBm", "1 MW", 0),
        ("dBm", "0.1 KW", 50),
        ("dBuV", "1 V", 120),
        ("dBuV", "10 UV", 20),
        ("PCT", "50 PCT", 50),
    ],
)
def test_units_without_multipliers(unit: str, text: str, value: int) -> None:
    assert Number(unit).parse(text) == value


@pytest.mark.parametrize(
    ("unit", "text", "error"),
    [
        ("dBm", "3 MDBM", -131),
        ("dBm", "3 V", -131),
        ("dBm", "3 DBV", -131),
        ("dBm", "0 W", -222),
        ("dBm", "-1 MW", -222),
        ("PCT", "50 MPCT", -131),
        ("V", "3 DBM", -131),
        ("CEL", "1 KCEL", -131),
        ("W", "1E30 DBM", -222),
        ("W", "9.8E37 DBM", -222),
    ],
)
def test_wrong_logarithmic_numbers(unit: str, text: str, error: int) -> None:
    with pytest.raises(ScpiError) as caught:
        Number(unit).parse(text)
    assert caught.value.number == error


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("INF", math.inf),
        ("infinity", math.inf),
        ("9.9E37", math.inf),
        ("MAX", math.inf),
        ("NINF", -math.inf),
        ("-9.9E37", -math.inf),
        ("MIN", -math.inf),
        ("9.8E37", 9.8e37),
    ],
)
def test_infinity(text: str, value: float) -> None:
    assert Number("V", minimum=-math.inf, maximum=math.inf).parse(text) == value


@pytest.mark.parametrize("text", ["1E32000", "9.91E37", "INF", "NAN"])
def test_infinity_is_not_allowed(text: str) -> None:
    with pytest.raises(ScpiError):
        Number(minimum=-math.inf).parse(text)


def test_not_a_number() -> None:
    assert math.isnan(Number(minimum=0, maximum=1, allow_nan=True).parse("nan"))


def test_unit_not_allowed() -> None:
    with pytest.raises(ScpiError, match="Suffix not allowed"):
        Number().parse("1 W")


@pytest.mark.parametrize(
    ("text", "value"),
    [("ON", True), ("off", False), ("0.4", False), ("0.5", True), ("2", True), ("-1", True)],
)
def test_booleans(text: str, value: bool) -> None:
    assert Boolean().parse(text) is value


@pytest.mark.parametrize(
    ("parameter", "text", "error"),
    [
        (Boolean(), "YES", "Invalid character data"),
        (Text(), "ON", "Data type error"),
        (Text(), "'ON\"", "Invalid string data"),
    ],
)
def test_wrong_words_and_strings(parameter: Boolean | Text, text: str, error: str) -> None:
    with pytest.raises(ScpiError, match=error):
        parameter.parse(text)


def test_separators_inside_expressions() -> None:
    assert next(parse("ROUT:CLOS (@1,(2,3)),4")).parameters == ["(@1,(2,3))", "4"]


def test_channel_list_in_a_message(instrument: Instrument) -> None:
    calls = record(instrument, "ROUTe:CLOSe", ChannelList(range(1, 5)), Number())
    assert run(instrument, "ROUT:CLOS (@1,2:4), 5")[1] == '0,"No error"'
    assert calls == [([1, 2, 3, 4], 5)]


def test_choices() -> None:
    choice = Choice("FIXed", "SWEep")
    assert choice.parse("swe") == "SWEep"
    assert choice.parse("FIXED") == "FIXed"
    with pytest.raises(ScpiError, match="Invalid character data"):
        choice.parse("FIXE")
    with pytest.raises(ValueError):
        Choice("FIXed", "FIX")


def test_number_of_parameters(instrument: Instrument) -> None:
    calls = record(instrument, "RAMP", Number(), Number(optional=True))
    run(instrument, "RAMP 1;RAMP 1,2")
    assert calls == [(1,), (1, 2)]
    assert error_number(run(instrument, "RAMP")) == -109
    assert error_number(run(instrument, "RAMP 1,,2")) == -109
    assert error_number(run(instrument, "RAMP 1,2,3")) == -108


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (True, "1"),
        (3, "3"),
        (1e-7, "1.0E-07"),
        (1.5e30, "1.5E+30"),
        (0.25, "0.25"),
        (math.nan, "9.91E+37"),
        (-math.inf, "-9.9E+37"),
        (Decimal("532.123456789012345678"), "532.123456789012345678"),
        (Decimal("0.10"), "0.10"),
        (Decimal("2E+9"), "2.0E+9"),
        (Decimal("NaN"), "9.91E+37"),
        (Decimal("Infinity"), "9.9E+37"),
        ([1, 2.5, "FIX"], "1,2.5,FIX"),
        ([Word("FIXed"), Word("L125")], "FIX,L125"),
        (Choice("FIXed", "SWEep").parse("sweep"), "SWE"),
    ],
)
def test_answers(instrument: Instrument, value: object, text: str) -> None:
    @instrument.command("VALue?")
    async def handler(context: Context) -> object:
        return value

    assert run(instrument, "VAL?") == (text, '0,"No error"')


@pytest.mark.parametrize(
    ("message", "answer", "error"),
    [
        ("VOLT? MAX", "5", 0),
        ("VOLT? minimum;:VOLT?", "0.5;1", 0),
        ("VOLT:LEV? DEF", None, -108),
        ("VOLT? 3", None, -108),
        ("VOLT? MAX,MAX", None, -108),
        ("RANG? MIN,DEF", "1,3", 0),
        ("RANG? MIN", None, -109),
        # The other command has a parameter that is not a number, or does not exist
        ("MODE? MAX", None, -108),
        ("TEMP? MAX", None, -108),
        ("CURR? MAX", "The program has the last word", 0),
    ],
)
def test_queries_for_limits(
    instrument: Instrument, message: str, answer: str | None, error: int
) -> None:
    record(instrument, "VOLTage[:LEVel]", Number("V", minimum=0.5, maximum=5))
    record(instrument, "RANGe", Number(minimum=1), Number(default=3))
    record(instrument, "MODE", Number(maximum=1), Boolean())
    record(instrument, "CURRent", Number(maximum=1))

    async def read(context: Context) -> int:
        return 1

    for pattern in ("VOLTage[:LEVel]?", "RANGe?", "MODE?", "TEMPerature?"):
        instrument.command(pattern)(read)

    @instrument.command("CURRent?", Choice("MAXimum", optional=True))
    async def read_current(context: Context, name: Word) -> str:
        return "The program has the last word"

    answer_and_error = run(instrument, message)
    assert (answer_and_error[0], error_number(answer_and_error)) == (answer, error)


def test_handler_decides_what_a_user_may_do(instrument: Instrument) -> None:
    @instrument.command("OUTPut", Boolean())
    async def handler(context: Context, state: bool) -> None:
        if context.user is None:
            raise ScpiError(-203, "log in first")

    assert run(instrument, "OUTP ON")[1] == '-203,"Command protected;log in first"'
    assert run(instrument, "OUTP ON", user="alice")[1] == '0,"No error"'


def test_message_ends_at_a_command_error_but_not_at_an_execution_error(
    instrument: Instrument,
) -> None:
    calls = record(instrument, "POWer", Number(maximum=5))
    run(instrument, "POW 9;POW 1")
    assert calls == [(1,)]
    run(instrument, "NOPE;POW 2")
    assert calls == [(1,)]
    # What comes before the mistake is still carried out
    run(instrument, "POW 3;POW 'x")
    assert calls == [(1,), (3,)]


def test_unexpected_exception_is_logged_and_hidden(
    instrument: Instrument, caplog: pytest.LogCaptureFixture
) -> None:
    @instrument.command("FAIL?")
    async def handler(context: Context) -> None:
        raise RuntimeError("secret")

    answer, error = run(instrument, "FAIL?;*IDN?;")
    assert answer == "Maker,Model 1,42,1.0"
    assert error == '-300,"Device-specific error;FAIL?"'
    assert "secret" in caplog.text


def test_answer_of_a_wrong_type(instrument: Instrument) -> None:
    @instrument.command("VALue?")
    async def handler(context: Context) -> dict[str, str]:
        return {}

    assert error_number(run(instrument, "VAL?")) == -300


def test_slow_command_does_not_block_other_clients(instrument: Instrument) -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        @instrument.command("SLOW?")
        async def slow(context: Context) -> int:
            started.set()
            await release.wait()
            return 1

        waiting = asyncio.create_task(Session(instrument).execute("SLOW?"))
        await started.wait()
        assert await Session(instrument).execute("*IDN?") == "Maker,Model 1,42,1.0"
        assert not waiting.done()
        release.set()
        assert await waiting == "1"

    asyncio.run(asyncio.wait_for(scenario(), 5))


def test_errors_belong_to_one_client(instrument: Instrument) -> None:
    async def scenario() -> None:
        first, second = Session(instrument), Session(instrument)
        await first.execute("NOPE")
        assert await second.execute("SYST:ERR?") == '0,"No error"'
        assert await first.execute("SYST:ERR?") == '-113,"Undefined header;:NOPE"'

    asyncio.run(scenario())


def test_nothing_can_be_asked_after_an_answer_without_an_end(instrument: Instrument) -> None:
    calls = record(instrument, "OUTPut", Boolean())
    answer, error = run(instrument, "*IDN?;SYST:VERS?;:OUTP OFF")
    assert answer == "Maker,Model 1,42,1.0"
    assert error == '-440,"Query UNTERMINATED after indefinite response"'
    assert calls == [(False,)]


def test_empty_commands_are_allowed(instrument: Instrument) -> None:
    calls = record(instrument, "POWer", Number())
    assert run(instrument, ";\x01POW\x02 1 ;; POW 2;\r\n") == (None, '0,"No error"')
    assert calls == [(1,), (2,)]


def test_words_have_at_most_12_characters(instrument: Instrument) -> None:
    assert error_number(run(instrument, "ABCDEFGHIJKL")) == -113
    assert error_number(run(instrument, "ABCDEFGHIJKLM")) == -112
    assert error_number(run(instrument, "OUTP" + 5000 * "1")) == -112
    with pytest.raises(ValueError, match="longer than 12"):
        record(instrument, "ABCDefghijklm")


def test_error_queue_overflow() -> None:
    queue = ErrorQueue(size=2)
    for _ in range(3):
        queue.push(ScpiError(-113))
    assert [queue.pop() for _ in range(3)] == [
        '-113,"Undefined header"',
        '-350,"Queue overflow"',
        '0,"No error"',
    ]


def test_error_text_is_safe_to_send() -> None:
    assert str(ScpiError(7, 'a"\nä', text="Mine")) == '7,"Mine;a""??"'
    with pytest.raises(ValueError):
        ScpiError(7)


@pytest.mark.parametrize("message", ["", " \n", ";", "*IDN?;", "1", "::A", "A::B", "*", "(", "A ("])
def test_malformed_messages_never_raise(instrument: Instrument, message: str) -> None:
    run(instrument, message)


@pytest.mark.parametrize("pattern", ["", "output", "[OUTPut]", "A::B", "OUTPut[:STATe", "A B"])
def test_wrong_patterns(instrument: Instrument, pattern: str) -> None:
    with pytest.raises(ValueError):
        record(instrument, pattern)


def test_registering_mistakes(instrument: Instrument) -> None:
    record(instrument, "OUTPut[:STATe]")
    with pytest.raises(ValueError, match="share :OUTP"):
        record(instrument, "OUTPost")
    with pytest.raises(ValueError, match="must come last"):
        record(instrument, "RAMP", Number(optional=True), Number())
    with pytest.raises(TypeError, match="async def"):
        instrument.command("PLAIN")(lambda context: None)  # type: ignore[type-var]
