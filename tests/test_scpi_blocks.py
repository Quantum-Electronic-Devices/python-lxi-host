import pytest
from loops import run_shared

from lxi_host.scpi import Block, Context, Identity, Instrument, ScpiError, Session, Text
from lxi_host.scpi.parser import find_line, split_lines

ALL_BYTES = bytes(range(256))
BLOCK = "#3256" + ALL_BYTES.decode("latin-1")


@pytest.mark.parametrize(
    "text, data",
    [
        ("#15Hello", b"Hello"),
        ("#3005Hello", b"Hello"),
        ("#0Hello", b"Hello"),
        ("#10", b""),
        ("#0", b""),
        (BLOCK, ALL_BYTES),
    ],
)
def test_blocks(text: str, data: bytes) -> None:
    assert Block().parse(text) == data


@pytest.mark.parametrize(
    "text, number",
    [
        ("Hello", -104),
        ("#", -104),
        ("#HFF", -104),
        ("#1", -161),
        ("#1x", -161),
        ("#2 5Hello", -161),
        ("#15Hell", -161),
        ("#15Hello1", -161),
    ],
)
def test_wrong_blocks(text: str, number: int) -> None:
    with pytest.raises(ScpiError) as info:
        Block().parse(text)
    assert info.value.number == number


@pytest.fixture
def session() -> Session:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))

    @instrument.command("DATA?", Block(), Text(optional=True), Block(optional=True))
    async def data(context: Context, *values: bytes | str) -> tuple[bytes | str, ...]:
        return values

    return Session(instrument)


@pytest.mark.parametrize(
    "message, answer",
    [
        (f"DATA? {BLOCK};DATA? #13  \n \n", f"{BLOCK};#13  \n"),
        (f"DATA? {BLOCK} , '#19;' , {BLOCK}\n", f"{BLOCK},#19;,{BLOCK}"),
        ("DATA? #0;\"',(\n", "#16;\"',(\n"),
        ("DATA? #11\u20ac", "#11?"),
        ("DATA? #11\xb0,'\xb0'", "#11\xb0,?"),
        ("DATA? #15Hell", None),
    ],
)
def test_blocks_in_a_message(session: Session, message: str, answer: str | None) -> None:
    assert run_shared(session.execute(message)) == answer


def test_lines_with_blocks() -> None:
    lines = [f"DATA? {BLOCK}", "DATA? 'it''s #19", 'A "B', "B #1x", "C #12\n\n", "D #0\n\n"]
    assert list(split_lines("\n \n".join(lines) + "\n")) == lines
    assert list(split_lines("\nC #12\n\n")) == ["C #12\n\n"]


def test_end_of_an_incomplete_block() -> None:
    assert find_line("A #15\nB\n") == (10, 10)
    assert find_line("A #15\nB\n12;B #13\n", 10) == (19, 19)
