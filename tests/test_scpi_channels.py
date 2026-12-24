import pytest

from lxi_host.scpi import ChannelList, ScpiError

SWITCH = ChannelList(range(1, 11))
MATRIX = ChannelList(range(1, 3), range(1, 9))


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
def test_channels(text, channels):
    assert SWITCH.parse(text) == channels


@pytest.mark.parametrize(
    ("text", "channels"),
    [
        ("(@2!8)", [(2, 8)]),
        ("(@1!1:2!3)", [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2), (2, 3)]),
        ("(@1!3:2!1)", [(1, 3), (1, 2), (1, 1), (2, 3), (2, 2), (2, 1)]),
    ],
)
def test_channels_with_two_dimensions(text, channels):
    assert MATRIX.parse(text) == channels


def test_channels_with_gaps():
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
        (SWITCH, "(@1:11)", -222),
        (MATRIX, "(@1)", -171),
        (MATRIX, "(@1!1:2)", -171),
        (MATRIX, "(@3!1)", -222),
        (SWITCH, "(@" + ",".join(["1:10"] * 1001) + ")", -223),
        (ChannelList(range(10**9)), "(@0:999999999)", -223),
    ],
)
def test_wrong_channels(parameter, text, error):
    with pytest.raises(ScpiError) as caught:
        parameter.parse(text)
    assert caught.value.number == error


def test_instrument_without_channels():
    with pytest.raises(ValueError, match="missing"):
        ChannelList()
