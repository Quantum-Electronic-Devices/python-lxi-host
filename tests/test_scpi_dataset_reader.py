import math
import struct
from datetime import datetime

import pytest
from loops import run_shared

from lxi_host.scpi import (
    Context,
    DataSet,
    DataSetParameter,
    Dimension,
    Identity,
    Instrument,
    NumberFormat,
    ReceivedDataSet,
    ScpiError,
    Session,
    Text,
    Word,
)

TIME = Dimension("X", "S", start=0.3, step=0.1, size=2)
VOLTAGE = Dimension("Y", "V", name='The "Y"')
CURRENT = Dimension("I", "A")
Y = 'DIM=Y(TYPE EXPL UNIT "V")'


def parse(text: str | bytes) -> ReceivedDataSet:
    assert isinstance(text, str)
    result = DataSetParameter().parse(text)
    assert isinstance(result, ReceivedDataSet)
    return result


def data_set(values: str, y: str = "", other: str = "") -> str:
    """Return a data set with one dimension."""
    return f"(DIF(VERS 1999.0){other}DIM=Y(TYPE EXPL {y} UNIT 'V')DATA(CURV(VAL {values})))"


@pytest.mark.parametrize(
    ("name", "length", "is_swapped"),
    [("ASCii", None, False), ("REAL", 32, True), ("INTeger", 8, True), ("UINTeger", 16, False)],
)
def test_round_trip(name: str, length: int | None, is_swapped: bool) -> None:
    """What the library writes can be read again."""
    number_format = NumberFormat()
    number_format.has_data_sets = True
    number_format.set_type(Word(name), length)
    if is_swapped:
        number_format.byte_order = Word("SWAPped")
    time = datetime(2026, 1, 2, 3, 4, 5, 60000)
    description = DataSet((TIME, VOLTAGE, CURRENT), name="Run 1", time=time)
    result = parse(number_format.encode([1, 2, 3, 41], description))
    assert result.numbers == [1, 2, 3, 41]
    assert result.data_set == description


def test_complete_data_set() -> None:
    """The long forms, white space and parts that don't matter here."""
    result = parse("""( dif (note "a ) b" version 1999.0)
        REMark (NOTE "one", 'two')
        ENCode (FORMat ASCii NVALue -1 ORANge 100 URANge -100)
        DIMension=YH (TYPE EXPLicit SCALe 2.0E-1 OFFSet -1 SIZE 5 UNITs "V")
        DIMension=X (TYPE IMPLicit UNITs "S")
        TRACe=H (INDependent (LABel X) DEPendent (LABel YH))
        DATA (CURVe (CTYPe NONE VALues 10, #H14 , -1,100,-100 CSUM 139)
              WAVeform (RISE (TIME 1.04E-003))) )""")
    assert result.numbers == pytest.approx([1, 3, math.nan, math.inf, -math.inf], nan_ok=True)
    assert result.data_set.dimensions == (
        Dimension("YH", "V"),
        Dimension("X", "S", start=1, step=1),
    )


def test_values() -> None:
    assert parse(data_set("1.5,9.9E37")).numbers == [1.5, math.inf]
    assert math.isnan(parse(data_set("9.91E37")).numbers[0])
    data = struct.pack("<2q", 1, -2).decode("latin-1")
    # A closing parenthesis in the block doesn't end the data set
    assert parse(data_set("#12)(")).numbers == [41, 40]
    assert parse(data_set(f"#216{data}", "ENC(FORM SINT64)")).numbers == [1, -2]


def test_order() -> None:
    dimensions = Y + 'DIM=I(TYPE EXPL SCAL 10 UNIT "A")'
    text = f"(DIF(VERS 1999){{}}{dimensions}DATA(CURV(VAL 1,2,3,4)))"
    assert parse(text.format("")).numbers == [1, 20, 3, 40]
    assert parse(text.format("ORD(BY DIM)")).numbers == [1, 30, 2, 40]


def test_changes_for_one_curve() -> None:
    data = "DATA(DELT(DIM=Y(SCAL 3))CURV(VAL 1,2))"
    text = f"(DIF(VERS 1999)DIM=Y(TYPE EXPL SCAL 2 OFFS 1 UNIT 'V'){data})"
    assert parse(text).numbers == [4, 7]


def test_several_curves() -> None:
    data = "DATA(CURV(NAME 'A' VAL 1))DATA(DELT(DIM=Y(SCAL 3))CURV(VAL 1,2))DATA(WAV(AMPL 1))"
    text = f"(DIF(VERS 1999)DIM=Y(TYPE EXPL SCAL 2 UNIT 'V'){data})"
    curves = DataSetParameter(several=True).parse(text)
    assert isinstance(curves, list)
    assert [(curve.data_set.curve, curve.numbers) for curve in curves] == [("A", [2]), ("", [3, 6])]
    with pytest.raises(ScpiError, match="2 curves"):
        parse(text)


def test_date() -> None:
    other = "IDEN(DATE 2026,1,2,2026,1,3{})"
    assert parse(data_set("1", other=other.format(""))).data_set.time == datetime(2026, 1, 2)
    text = data_set("1", other=other.format(" TIME 23,59,60"))
    assert parse(text).data_set.time == datetime(2026, 1, 3)


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("1,2", -104),
        ("(1)", -171),
        ("()", -171),
        ("(ABC 1)", -171),
        ("(DIF(VERS 1)) 1", -171),
        ("(DIF(VERS 1,))", -171),
        ("(DIF(VERS 'a))", -171),
        ("(DIF(VERS 1)", -171),
        ("(DIF" + "(A" * 20 + ")" * 21, -171),
        ("(DIF(VERS 1))", -224),
        (f"(DIF(VERS 1){Y}DATA(CURV(NAME 'a')))", -224),
        ("(DIF(VERS 1)DATA(CURV(VAL 1)))", -224),
        ("(DIF(VERS 1)DIM(TYPE EXPL)DATA(CURV(VAL 1)))", -224),
        ("(DIF(VERS 1)DIM=Y(UNIT 'V')DATA(CURV(VAL 1)))", -224),
        (f"(DIF(VERS 1){Y}DATA(CURV(VAL 1)CURV(VAL 2)))", -224),
        (data_set("1", "SIZE 2"), -224),
        (data_set("#11a", "ENC(FORM ASC)"), -224),
        (data_set("#11a", "ENC(FORM INT16)"), -161),
        (data_set("1", other="IDEN(DATE 2026,1)"), -224),
        (data_set("1", other="IDEN(DATE 1E30,1,1)"), -224),
        (data_set("#11a", other="DIM=I(TYPE EXPL ENC(FORM IFP32))"), -224),
    ],
)
def test_errors(text: str, number: int) -> None:
    with pytest.raises(ScpiError) as error:
        parse(text)
    assert error.value.number == number


def test_command() -> None:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    traces = []

    @instrument.command("TRACe:DATA", Text(), DataSetParameter())
    async def set_trace(context: Context, name: str, trace: ReceivedDataSet) -> None:
        traces.append((name, trace.numbers))

    session = Session(instrument)
    text = data_set("#13;)\n")
    answer = run_shared(session.execute(f"TRAC:DATA 'A',{text};:SYST:HELP:SYNT? 'TRAC:DATA'"))
    assert traces == [("A", [59, 41, 10])]
    assert answer is not None and "<string>,<dif_expression>" in answer


def test_text_after_the_end() -> None:
    with pytest.raises(ScpiError, match="wrong at character 15"):
        parse("(DIF(VERS 1)) 1")
