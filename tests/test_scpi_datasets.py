import struct
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TypedDict

import pytest
from loops import run_shared

from lxi_host.scpi import (
    Context,
    DataSet,
    DataSetParameter,
    Dimension,
    Identity,
    Instrument,
    Session,
    add_format_commands,
)

TIME = Dimension("X", "S", start=0.5, step=0.1)
VOLTAGE = Dimension("Y", "V")
CURRENT = Dimension("I", "A")


class Bench:
    def __init__(self) -> None:
        self.instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
        self.numbers: Sequence[float] = [1, 2.5, 3]
        self.data_set = DataSet((TIME, VOLTAGE))
        add_format_commands(self.instrument, data_sets=True)

        @self.instrument.command("TRACe?")
        async def get_trace(context: Context) -> bytes | str:
            return context.format.encode(self.numbers, self.data_set)

        @self.instrument.command("*RST")
        async def reset(context: Context) -> None:
            pass

        self.session = Session(self.instrument)

    def ask(self, message: str) -> str:
        answer = run_shared(self.session.execute(message))
        assert answer is not None
        return answer


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_data_set(bench: Bench) -> None:
    answer = bench.ask("FORM:DINT?;DINT ON;DINT?;:TRAC?")
    assert answer == (
        "0;1;(DIF(VERS 1999.0)ENC(FORM ASC)"
        'DIM=X(TYPE IMPL SCAL 0.1 OFFS 0.4 SIZE 3 UNIT "S")'
        'DIM=Y(TYPE EXPL SIZE 3 UNIT "V")'
        "DATA(CURV(VAL 1,2.5,3)))"
    )
    assert bench.ask("FORM:DINT OFF;:TRAC?") == "1,2.5,3"
    assert bench.ask("FORM:DINT ON;*RST;:TRAC?") == "1,2.5,3"


def test_names_and_time(bench: Bench) -> None:
    time = datetime(2026, 1, 2, 3, 4, 5, 60000)
    bench.data_set = DataSet((Dimension("Y", "", name='The "Y"'),), name="Run 1", time=time)
    assert bench.ask("FORM:DINT ON;:TRAC?") == (
        '(DIF(VERS 1999.0)IDEN(NAME "Run 1" DATE 2026,1,2 TIME 3,4,5.060000)ENC(FORM ASC)'
        'DIM=Y(NAME "The ""Y""" TYPE EXPL SIZE 3 UNIT "")DATA(CURV(VAL 1,2.5,3)))'
    )


@pytest.mark.parametrize(
    ("command", "code", "encoding"),
    [
        ("REAL,32", ">3f", "IFP32"),
        ("REAL;:FORM:BORD SWAP", "<3d", "SFP64"),
        ("INT", ">3h", "INT16"),
        ("INT,8;:FORM:BORD SWAP", "3b", "INT8"),
        ("UINT,32;:FORM:BORD SWAP", "<3I", "SUINT32"),
    ],
)
def test_block(bench: Bench, command: str, code: str, encoding: str) -> None:
    bench.numbers = [1, 100, 3]
    answer = bench.ask(f"FORM:DINT ON;:FORM {command};:TRAC?")
    data = struct.pack(code, *bench.numbers).decode("latin-1")
    length = str(len(data))
    assert f"ENC(FORM {encoding})" in answer
    assert answer.endswith(f"DATA(CURV(VAL #{len(length)}{length}{data})))")


@pytest.mark.parametrize(
    ("dimensions", "count", "sizes"),
    [
        ((TIME, VOLTAGE, CURRENT), 6, [3, 3, 3]),
        ((Dimension("Z", "M", step=1, size=2), TIME, VOLTAGE), 6, [2, 3, 6]),
        ((Dimension("X", "S", step=1, size=4), VOLTAGE), 4, [4, 4]),
        ((VOLTAGE,), 2, [2]),
    ],
)
def test_sizes(
    bench: Bench, dimensions: tuple[Dimension, ...], count: int, sizes: list[int]
) -> None:
    bench.data_set = DataSet(dimensions)
    bench.numbers = range(count)
    answer = bench.ask("FORM:DINT ON;:TRAC?")
    assert [int(part.split()[0]) for part in answer.split("SIZE ")[1:]] == sizes


@pytest.mark.parametrize(
    ("dimensions", "count"),
    [
        ((TIME, VOLTAGE, CURRENT), 5),
        ((Dimension("X", "S", step=1, size=4), VOLTAGE), 5),
        ((Dimension("Z", "M", step=1, size=2), TIME, VOLTAGE), 5),
        ((Dimension("Z", "M", step=1), TIME, VOLTAGE), 6),
        ((TIME, VOLTAGE), 0),
    ],
)
def test_wrong_number_of_values(dimensions: tuple[Dimension, ...], count: int) -> None:
    with pytest.raises(ValueError, match="fit|no size"):
        DataSet(dimensions).find_sizes(count)


def test_wrong_dimensions() -> None:
    with pytest.raises(ValueError, match="label"):
        DataSet((VOLTAGE, VOLTAGE))
    with pytest.raises(ValueError, match="no step"):
        DataSet((TIME,))


class DimensionOptions(TypedDict, total=False):
    label: str
    unit: str
    start: float
    step: float
    size: int


@pytest.mark.parametrize(
    "values",
    [
        {"label": "x"},
        {"label": "X" * 13},
        {"start": 1},
        {"size": 2},
        {"step": 0},
        {"step": 1, "size": 0},
        {"unit": "\N{DEGREE SIGN}C"},
    ],
)
def test_wrong_dimension(values: DimensionOptions) -> None:
    with pytest.raises(ValueError, match="label|need a step|can't be 0|ASCII"):
        replace(VOLTAGE, **values)


def ask_for_curves(bench: Bench, message: str, *curves: tuple[list[int], DataSet]) -> str:
    @bench.instrument.command("CURVes?")
    async def get_curves(context: Context) -> bytes | str:
        return context.format.encode_curves(curves)

    return bench.ask(message)


def test_curves(bench: Bench) -> None:
    first = DataSet((TIME, VOLTAGE), curve="CH1")
    curves = ([1, 2], first), ([3, 4], replace(first, curve="CH2"))
    answer = ask_for_curves(bench, "CURV?;:FORM:DINT ON;:CURV?", *curves)
    assert answer == (
        "1,2,3,4;(DIF(VERS 1999.0)ENC(FORM ASC)"
        'DIM=X(TYPE IMPL SCAL 0.1 OFFS 0.4 SIZE 2 UNIT "S")'
        'DIM=Y(TYPE EXPL SIZE 2 UNIT "V")'
        'DATA(CURV(NAME "CH1" VAL 1,2))DATA(CURV(NAME "CH2" VAL 3,4)))'
    )


def test_curves_with_differences(bench: Bench) -> None:
    """The curves can have another start, size and time."""
    time = datetime(2026, 1, 2)
    sets = [
        DataSet((Dimension("X", "S", start=start, step=0.5, size=size), VOLTAGE), "Run", when)
        for start, size, when in [(1, 1, time), (2, 3, None), (1, 1, time + timedelta(hours=1))]
    ]
    curves = list(zip([[1], [2, 3, 4], [5]], sets, strict=True))
    answer = ask_for_curves(bench, "FORM INT,8;:FORM:DINT ON;:CURV?", *curves)
    result = DataSetParameter(several=True).parse(answer)
    assert isinstance(result, list)
    assert [(curve.numbers, curve.data_set) for curve in result] == curves


def test_wrong_curves(bench: Bench) -> None:
    bench.session.format.has_data_sets = True
    with pytest.raises(ValueError, match="needs a curve"):
        bench.session.format.encode_curves([])
    with pytest.raises(ValueError, match="same dimensions"):
        bench.session.format.encode_curves([([1], DataSet((VOLTAGE,))), ([1], DataSet((CURRENT,)))])


def test_without_data_sets() -> None:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    add_format_commands(instrument)
    session = Session(instrument)
    assert run_shared(session.execute("FORM:DINT ON;:SYST:ERR:CODE?")) is None
    assert run_shared(session.execute("SYST:ERR:CODE?")) == "-113"
