import math
import struct

import pytest
from loops import run_shared

from lxi_host.scpi import (
    Context,
    Identity,
    Instrument,
    Number,
    Numbers,
    Session,
    add_format_commands,
)


class Bench:
    def __init__(self) -> None:
        self.instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
        self.trace: list[float] | None = []
        add_format_commands(self.instrument)

        @self.instrument.command("TRACe?")
        async def get_trace(context: Context) -> bytes | str:
            return context.format.encode(self.trace or [])

        @self.instrument.command("TRACe", Number(), Numbers("V", maximum=100, optional=True))
        async def set_trace(
            context: Context, channel: float, voltages: list[float] | None = None
        ) -> None:
            self.trace = voltages

        @self.instrument.command("*RST")
        async def reset(context: Context) -> None:
            pass

        self.session = Session(self.instrument)

    def run(self, message: str) -> tuple[str | None, str]:
        return run_shared(self.session.execute(message)), self.session.errors.pop()

    def ask(self, message: str) -> str | None:
        answer, error = self.run(message)
        assert error.startswith("0,")
        return answer


@pytest.fixture
def bench() -> Bench:
    return Bench()


def block(data: bytes) -> str:
    return f"#{len(str(len(data)))}{len(data)}{data.decode('latin-1')}"


@pytest.mark.parametrize(
    "command, numbers, answer",
    [
        ("ASC", [1, -2.5, math.nan], "1,-2.5,9.91E+37"),
        ("ASC,3", [1, -2.555, math.inf], "1.00E+00,-2.56E+00,9.9E+37"),
        ("HEX", [10, 255.4], "#HA,#HFF"),
        ("HEX,4", [10, 65536], "#H000A,#H10000"),
        ("BIN,4", [5], "#B0101"),
        ("OCT", [8], "#Q10"),
        ("INT", [1, -2], block(struct.pack(">2h", 1, -2))),
        ("INT,8", [-128, 127], block(b"\x80\x7f")),
        ("INT,32", [1.6], block(struct.pack(">i", 2))),
        ("UINT", [65535], block(b"\xff\xff")),
        ("UINT,64", [2**64 - 1], block(b"\xff" * 8)),
        ("REAL", [0.1, -math.inf], block(struct.pack(">2d", 0.1, -math.inf))),
        ("REAL,32", [0.5], block(struct.pack(">f", 0.5))),
        ("REAL,32;:FORM:BORD SWAP", [0.5], block(struct.pack("<f", 0.5))),
        ("REAL", [], "#10"),
        ("REAL;:FORM:BORD SWAP;*RST", [1], "1"),
    ],
)
def test_answers(bench: Bench, command: str, numbers: list[float], answer: str) -> None:
    bench.trace = numbers
    assert bench.ask(f"FORM {command};:TRAC?") == answer


@pytest.mark.parametrize(
    "command, number",
    [
        ("INT", 32768),
        ("INT", -32769),
        ("INT", math.nan),
        ("UINT", -1),
        ("HEX", -1),
        ("BIN", math.inf),
        ("REAL,32", 1e39),
    ],
)
def test_numbers_that_do_not_fit(bench: Bench, command: str, number: float) -> None:
    bench.trace = [number]
    answer, error = bench.run(f"FORM {command};:TRAC?")
    assert answer is None
    assert error.startswith("-222,")


def test_settings_belong_to_one_client(bench: Bench) -> None:
    other = Session(bench.instrument)
    assert bench.ask("FORM?;:FORM:BORD?") == "ASC,0;NORM"
    assert bench.ask("FORM INT;:FORM:BORD SWAP;:FORM?;:FORM:BORD?") == "INT,16;SWAP"
    assert run_shared(other.execute("FORM?;:FORM:BORD?")) == "ASC,0;NORM"


@pytest.mark.parametrize(
    "parameters, error", [("INT,64", -224), ("ASC,18", -222), ("HEX,-1", -222), ("PACK", -141)]
)
def test_wrong_formats(bench: Bench, parameters: str, error: int) -> None:
    assert bench.run(f"FORM {parameters}")[1].startswith(f"{error},")
    assert bench.ask("FORM?") == "ASC,0"


@pytest.mark.parametrize(
    "command, numbers, voltages",
    [
        ("ASC", "1,2.5,3 mV", [1, 2.5, 0.003]),
        # Text is always possible
        ("REAL", "1", [1]),
        ("REAL", block(struct.pack(">2d", 1, 2.5)), [1, 2.5]),
        ("INT;:FORM:BORD SWAP", block(b"\x01\x00"), [1]),
        ("INT", "#0\x00\n", [10]),
    ],
)
def test_numbers(bench: Bench, command: str, numbers: str, voltages: list[float]) -> None:
    assert bench.ask(f"FORM {command};:TRAC 1,{numbers}") is None
    assert bench.trace == voltages


def test_no_numbers(bench: Bench) -> None:
    assert bench.ask("TRAC 1") is None
    assert bench.trace is None


@pytest.mark.parametrize(
    "command, error",
    [
        ("TRAC", -109),
        ("TRAC 1,2,101", -222),
        ("TRAC 1,2,X", -148),
        ("TRAC 1,#12ab", -168),
        ("FORM INT;:TRAC 1,#13abc", -161),
        ("FORM INT;:TRAC 1,#12\x00\x65", -222),
        (f"FORM REAL;:TRAC 1,{block(struct.pack('>d', math.nan))}", -222),
        (f"FORM REAL;:TRAC 1,{block(struct.pack('>d', -math.inf))}", -222),
    ],
)
def test_wrong_numbers(bench: Bench, command: str, error: int) -> None:
    assert bench.run(command)[1].startswith(f"{error},")
    assert bench.trace == []


def test_numbers_come_last(bench: Bench) -> None:
    async def handler(context: Context) -> None:
        pass

    with pytest.raises(ValueError):
        bench.instrument.command("DATA", Numbers(), Number())(handler)
