import math

import pytest

from lxi_host.scpi import Number, ScpiError


@pytest.mark.parametrize(
    ("unit", "text", "value"),
    [
        ("W", "30 DBM", 1),
        ("W", "3 DBMW", pytest.approx(0.00199526231496888)),
        ("W", "20 DBW", 100),
        ("W", "2 MW", 0.002),
        ("DBM", "30 DBUW", 0),
        ("V", "120 DBUV", 1),
        ("A", "-20 DBA", 0.1),
        ("CEL", "300 K", 26.85),
        ("CEL", "32 FAR", 0),
        ("CEL", "300 MK", -272.85),
        ("FAR", "20 CEL", 68),
        ("K", "-459.67 FAR", 0),
        ("RAD", "180 DEG", math.pi),
        ("DEG", "1 RAD", pytest.approx(57.2957795130823)),
        ("S", "2 MIN", 120),
        ("S", "0.5 HR", 1800),
        ("S", "2 MS", 0.002),
        ("HR", "90 MIN", 1.5),
    ],
)
def test_related_units(unit: str, text: str, value: float) -> None:
    assert Number(unit).parse(text) == value


def test_limit_in_another_unit() -> None:
    """The limit is valid, even if the conversion is a bit off."""
    number = Number("W", minimum=0, maximum=5)
    assert number.parse("36.98970004336019 DBM") == 5
    with pytest.raises(ScpiError, match="Data out of range"):
        number.parse("36.99 DBM")


def test_difference() -> None:
    """A difference of 5 K is no temperature, so it can't be converted into 9 FAR."""
    assert Number("K", is_difference=True).parse("5 K") == 5
    with pytest.raises(ScpiError, match="Invalid suffix"):
        Number("K", is_difference=True).parse("9 FAR")
