import pytest

from lxi_host.scpi import DataSetParameter, ReceivedDataSet, ScpiError
from lxi_host.scpi.checksums import has_checksum


@pytest.mark.parametrize(
    ("kind", "checksum"),
    [
        # The published check values of the common variants
        ("CRC16", 0xBB3D),
        ("CRC16", 0xFEE8),
        ("CRC16", 0x4B37),
        ("CRC16", 0xAEE7),
        ("CCITT", 0x2189),
        ("CCITT", 0x31C3),
        ("CCITT", 0x29B1),
        ("CCITT", 0x906E),
        ("SUM8", 0xDD),
        ("SUM8", 0x31),
        ("SUM16", 0x1DD),
    ],
)
def test_checksum(kind: str, checksum: int) -> None:
    assert has_checksum(b"123456789", kind, checksum)
    assert not has_checksum(b"123456780", kind, checksum)


def parse(curve: str) -> list[float]:
    text = f"(DIF(VERS 1999.0)DIM=Y(TYPE EXPL UNIT 'V')DATA(CURV({curve})))"
    data_set = DataSetParameter().parse(text)
    assert isinstance(data_set, ReceivedDataSet)
    return data_set.numbers


def test_data_set() -> None:
    # CRC16 applies if there is no CTYPe
    assert parse("VAL #19123456789 CSUM 47933") == list(b"123456789")
    # White space and commas don't count, but signs and points do
    checksum = sum(b"-1.52E3")
    assert parse(f"CTYP SUM16 VAL -1.5 , 2E3 CSUM {checksum}") == [-1.5, 2000]
    assert parse("CTYP NONE VAL 1 CSUM 5") == [1]


@pytest.mark.parametrize(
    ("curve", "number"),
    [("VAL #19123456780 CSUM 47933", -230), ("CTYP SUM32 VAL 1 CSUM 49", -224)],
)
def test_wrong_checksum(curve: str, number: int) -> None:
    with pytest.raises(ScpiError) as error:
        parse(curve)
    assert error.value.number == number
