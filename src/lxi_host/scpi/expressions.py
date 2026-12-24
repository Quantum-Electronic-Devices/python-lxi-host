"""Expressions in parentheses as a command parameter (SCPI-99, chapter 8.3)."""

import re
from dataclasses import dataclass

from .errors import ScpiError
from .parameters import Number
from .parser import WHITE_SPACE

_LIST = re.compile(r"\(([^()]*)\)")


@dataclass(frozen=True)
class NumericList:
    """Numbers and ranges of numbers, such as (-1.5,2:4).

    The value is a list with the first and the last number of each range: (-1.5, -1.5), (2, 4). Both
    belong to the range.
    """

    minimum: float | None = None
    maximum: float | None = None
    optional: bool = False

    @property
    def syntax(self) -> str:
        return "<numeric_list>"

    def parse(self, text: str) -> list[tuple[float, float]]:
        if not text.startswith("("):
            raise ScpiError(-104, text)
        match = _LIST.fullmatch(text)
        if not match:
            raise ScpiError(-171, text)
        if not match[1].strip(WHITE_SPACE):
            return []
        return [self._parse_range(item) for item in match[1].split(",")]

    def _parse_range(self, text: str) -> tuple[float, float]:
        limits = [limit.strip(WHITE_SPACE) for limit in text.split(":")]
        if len(limits) > 2 or "" in limits:
            raise ScpiError(-171, text)
        number = Number(minimum=self.minimum, maximum=self.maximum)
        first, last = number.parse(limits[0]), number.parse(limits[-1])
        if first > last:
            raise ScpiError(-171, f"{text} is not in ascending order")
        return first, last
