"""Lists of numbers that describe themselves (SCPI-99, volume 3: Data Interchange Format)."""

import math
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from .parameters import Expression, format_value, quote
from .system import SCPI_VERSION

_LABEL = re.compile(r"[A-Z]\w{0,11}", re.ASCII)


def _check_text(text: str) -> None:
    if not (text.isascii() and text.isprintable()):
        raise ValueError(f"{text!r} must be printable ASCII")


@dataclass(frozen=True)
class Dimension:
    """One quantity of a data set, such as the time or the voltage of a trace.

    With a step, its values have equal distances and are not sent. The first one is start. If there
    are several of these, all except one need the size, which is the number of values. The last one
    changes the fastest. Without a step, the values are in the list of numbers.
    """

    label: str
    """A short name in upper case, with letters, digits and underscores."""
    unit: str
    """Such as V, without a multiplier, or empty if there is none."""
    name: str = ""
    start: float = 0
    step: float | None = None
    size: int | None = None

    def __post_init__(self) -> None:
        if not _LABEL.fullmatch(self.label):
            raise ValueError(f"{self.label!r} is not a valid label")
        _check_text(self.unit)
        _check_text(self.name)
        if self.step is None and (self.start or self.size is not None):
            raise ValueError(f"{self.label}: start and size need a step")
        if self.step == 0 or (self.size is not None and self.size < 1):
            raise ValueError(f"{self.label}: the step can't be 0, and the size must be positive")

    def format(self, size: int) -> str:
        text = f"DIM={self.label}("
        if self.name:
            text += f"NAME {quote(self.name)} "
        if self.step is None:
            text += "TYPE EXPL"
        else:
            step = Decimal(str(self.step))
            # The standard counts from 1
            offset = Decimal(str(self.start)) - step
            text += f"TYPE IMPL SCAL {format_value(step)} OFFS {format_value(offset)}"
        return f"{text} SIZE {size} UNIT {quote(self.unit)})"


@dataclass(frozen=True)
class DataSet:
    """What a list of numbers means, for NumberFormat.encode().

    If several dimensions have no step, the list contains one number for each of them, then the
    next number for each of them, and so on.
    """

    dimensions: tuple[Dimension, ...]
    name: str = ""
    time: datetime | None = None
    """When the numbers were measured."""

    def __post_init__(self) -> None:
        _check_text(self.name)
        labels = {dimension.label for dimension in self.dimensions}
        if len(labels) < len(self.dimensions):
            raise ValueError("Each dimension needs its own label")
        if all(dimension.step is not None for dimension in self.dimensions):
            raise ValueError("One dimension must have no step")

    def format(self, values: str, count: int, encoding: str) -> Expression:
        """Return the data set with these values, which are count numbers with this encoding."""
        dimensions = zip(self.dimensions, self._find_sizes(count), strict=True)
        return Expression(
            f"(DIF(VERS {SCPI_VERSION}){self._format_identity()}ENC(FORM {encoding})"
            + "".join(dimension.format(size) for dimension, size in dimensions)
            + f"DATA(CURV(VAL {values})))"
        )

    def _format_identity(self) -> str:
        parts = []
        if self.name:
            parts.append(f"NAME {quote(self.name)}")
        if self.time:
            seconds = f"{self.time.second}.{self.time.microsecond:06}"
            parts.append(f"DATE {self.time.year},{self.time.month},{self.time.day}")
            parts.append(f"TIME {self.time.hour},{self.time.minute},{seconds}")
        return f"IDEN({' '.join(parts)})" if parts else ""

    def _find_sizes(self, count: int) -> list[int]:
        """Return the number of values of each dimension."""
        steps = [dimension for dimension in self.dimensions if dimension.step is not None]
        points, rest = divmod(count, len(self.dimensions) - len(steps))
        sizes = [dimension.size for dimension in steps]
        if sizes.count(None) > 1:
            raise ValueError("Only one dimension with a step can have no size")
        product = math.prod(size for size in sizes if size is not None)
        missing = points // product if None in sizes else 1
        if rest or not points or (steps and product * missing != points):
            raise ValueError(f"{count} numbers do not fit the dimensions")
        return [
            points if dimension.step is None else dimension.size or missing
            for dimension in self.dimensions
        ]
