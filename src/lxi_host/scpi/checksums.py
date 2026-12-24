"""The checksums in data sets (SCPI-99, volume 3, chapter 6.2.3)."""

from collections.abc import Iterator
from functools import cache, reduce
from operator import xor

_POLYNOMIALS = {"CRC16": 0x8005, "CCITT": 0x1021}
_REVERSED_BYTES = bytes(int(f"{byte:08b}"[::-1], 2) for byte in range(256))


def has_checksum(data: bytes, kind: str, checksum: int) -> bool:
    """Return whether the checksum fits the data. A kind that is not known is a ValueError.

    The standard doesn't say where the calculation starts and which bit comes first, and programs
    differ in this. So each of the common ways counts.
    """
    if kind in _POLYNOMIALS:
        return checksum in _find_crcs(data, _POLYNOMIALS[kind])
    if kind == "SUM8":
        return checksum in (sum(data) & 0xFF, reduce(xor, data, 0))
    if kind == "SUM16":
        return checksum == sum(data) & 0xFFFF
    raise ValueError(f"there is no CTYPe {kind}")


def _find_crcs(data: bytes, polynomial: int) -> Iterator[int]:
    reversed_data = data.translate(_REVERSED_BYTES)
    for start in 0, 0xFFFF:
        crc = int(f"{_calculate_crc(reversed_data, polynomial, start):016b}"[::-1], 2)
        yield crc
        # Some programs invert the result
        if start:
            yield crc ^ 0xFFFF
        yield _calculate_crc(data, polynomial, start)


def _calculate_crc(data: bytes, polynomial: int, start: int) -> int:
    table = _create_table(polynomial)
    crc = start
    for byte in data:
        crc = (crc << 8 & 0xFFFF) ^ table[crc >> 8 ^ byte]
    return crc


@cache
def _create_table(polynomial: int) -> list[int]:
    """Return the change of the checksum for each value of its upper byte."""
    table = []
    for byte in range(256):
        crc = byte << 8
        for _ in range(8):
            crc = crc << 1 ^ (0x10000 | polynomial if crc & 0x8000 else 0)
        table.append(crc)
    return table
