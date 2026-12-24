import pytest

from lxi_host.scpi import Number, ScpiError


@pytest.mark.parametrize(
    "text, value",
    [
        ("(1)", 1),
        ("(0.1 + 0.2)", 0.3),
        ("(1+2*3)", 7),
        ("((1+2)*3)", 9),
        ("(10-3-2)", 5),
        ("(12/3*2)", 8),
        ("(2^3^2)", 64),
        ("(-2^2)", 4),
        ("(2^-1)", 0.5),
        ("(2*-3)", -6),
        ("(2--3)", 5),
        ("(+1e1 - 1E-1)", 9.9),
        ("(17 mod 5 + 17 div 5)", 5),
        ("(6 AND 3 OR 8)", 10),
        ("(8 OR 6 AND 3)", 10),
        ("(6 EXOR 3)", 5),
        ("(#HFF AND NOT 1)", 254),
        ("(NOT 1 + 1)", -3),
        ("(2*NOT 0)", -2),
        ("(#B11 + #Q10)", 11),
        ("(MAX/2)", 500),
        ("(maximum - DEF)", 990),
    ],
)
def test_calculations(text: str, value: float) -> None:
    assert Number("V", maximum=1000, default=10).parse(text) == value


@pytest.mark.parametrize(
    "text, error",
    [
        ("()", -171),
        ("(1+)", -171),
        ("(*1)", -171),
        ("(1 2)", -171),
        ("(1)2", -171),
        ("(1)+2", -171),
        ("(1", -171),
        ("(1))", -171),
        ("(1!2)", -171),
        ("(1 V)", -171),
        ("(#B2)", -171),
        ("(MIN)", -171),
        ("(" * 1000 + "1" + ")" * 1000, -171),
        ("(" + "-" * 1000 + "1)", -171),
        ("(1/0)", -261),
        ("(1 MOD 0)", -261),
        ("((-1)^0.5)", -261),
        ("(9^9^9^9^9^9^9^9^9)", -261),
        ("(1E99 AND 1)", -261),
        ("(1E30*1E30)", -222),
        ("(600*2)", -222),
    ],
)
def test_wrong_calculations(text: str, error: int) -> None:
    with pytest.raises(ScpiError) as info:
        Number("V", maximum=1000).parse(text)
    assert info.value.number == error


def test_long_calculation() -> None:
    assert Number().parse("(" + "+".join(["1"] * 10_000) + ")") == 10_000
