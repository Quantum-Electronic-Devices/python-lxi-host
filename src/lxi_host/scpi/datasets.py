"""Lists of numbers that describe themselves (SCPI-99, volume 3: Data Interchange Format)."""

import math
import re
from collections.abc import Sequence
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
        kind = "EXPL" if self.step is None else "IMPL"
        return f"{text}TYPE {kind} {self.format_range(size)} UNIT {quote(self.unit)})"

    def format_range(self, size: int) -> str:
        """Return the part that can be another one for each curve."""
        if self.step is None:
            return f"SIZE {size}"
        step = Decimal(str(self.step))
        # The standard counts from 1
        offset = Decimal(str(self.start)) - step
        return f"SCAL {format_value(step)} OFFS {format_value(offset)} SIZE {size}"


@dataclass(frozen=True)
class DataSet:
    """What a list of numbers means, for NumberFormat.encode() and encode_curves().

    If several dimensions have no step, the list contains one number for each of them, then the
    next number for each of them, and so on.
    """

    dimensions: tuple[Dimension, ...]
    name: str = ""
    time: datetime | None = None
    """When the numbers were measured."""
    curve: str = ""
    """The name of these numbers, to tell several curves apart."""

    def __post_init__(self) -> None:
        _check_text(self.name)
        _check_text(self.curve)
        labels = {dimension.label for dimension in self.dimensions}
        if len(labels) < len(self.dimensions):
            raise ValueError("Each dimension needs its own label")
        if all(dimension.step is not None for dimension in self.dimensions):
            raise ValueError("One dimension must have no step")

    def find_sizes(self, count: int) -> list[int]:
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


@dataclass(frozen=True)
class Curve:
    """The numbers of one curve, already in the format for the client."""

    data_set: DataSet
    values: str
    count: int

    def format_dimensions(self) -> str:
        return "".join(dimension.format(size) for dimension, size in self._sizes)

    def format_changes(self, has_time: bool) -> str:
        """Return what is different from the first curve. The time is only added if wanted."""
        text = "".join(
            f"DIM={dimension.label}({dimension.format_range(size)})"
            for dimension, size in self._sizes
        )
        return f"DELT({text}{_format_time(self.data_set.time) if has_time else ''})"

    def format_values(self) -> str:
        name = f"NAME {quote(self.data_set.curve)} " if self.data_set.curve else ""
        return f"CURV({name}VAL {self.values})"

    @property
    def layout(self) -> tuple[object, ...]:
        """What has to be the same for all curves."""
        dimensions = self.data_set.dimensions
        return self.data_set.name, [(d.label, d.unit, d.name, d.step is None) for d in dimensions]

    @property
    def _sizes(self) -> list[tuple[Dimension, int]]:
        sizes = self.data_set.find_sizes(self.count)
        return list(zip(self.data_set.dimensions, sizes, strict=True))


def format_curves(curves: Sequence[Curve], encoding: str) -> Expression:
    """Return a data set with these curves, whose numbers have this encoding."""
    if not curves:
        raise ValueError("a data set needs a curve")
    first = curves[0]
    if any(curve.layout != first.layout for curve in curves):
        raise ValueError("all curves need the same name of the data set and the same dimensions")
    has_times = any(curve.data_set.time != first.data_set.time for curve in curves)
    dimensions = first.format_dimensions()
    name = f"NAME {quote(first.data_set.name)}" if first.data_set.name else ""
    identity = name + ("" if has_times else _format_time(first.data_set.time))
    text = f"(DIF(VERS {SCPI_VERSION})"
    if identity:
        text += f"IDEN({identity.strip()})"
    text += f"ENC(FORM {encoding}){dimensions}"
    for curve in curves:
        is_different = has_times or curve.format_dimensions() != dimensions
        changes = curve.format_changes(has_times) if is_different else ""
        text += f"DATA({changes}{curve.format_values()})"
    return Expression(f"{text})")


def _format_time(time: datetime | None) -> str:
    if time is None:
        return ""
    seconds = f"{time.second}.{time.microsecond:06}"
    return f" DATE {time.year},{time.month},{time.day} TIME {time.hour},{time.minute},{seconds}"
