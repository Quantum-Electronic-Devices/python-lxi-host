"""Reads the data sets that clients send (SCPI-99, volume 3: Data Interchange Format)."""

import math
import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from .checksums import has_checksum
from .datasets import DataSet, Dimension
from .errors import ScpiError
from .parameters import Block, Number, Text, split_mnemonic
from .parser import WHITE_SPACE, find_block_end

_WORD = re.compile(r"[A-Z]\w*", re.ASCII | re.IGNORECASE)
_STRING = re.compile(r"\"[^\"]*\"|'[^']*'")
_NUMBER = re.compile(r"[-+.\w#]+", re.ASCII)
_MAX_DEPTH = 10
_NOT_A_NUMBER = 9.91e37
# The codes of the module struct. The names of the formats start with S for the swapped byte order.
_CODES = {"INT8": "b", "INT16": "h", "INT32": "i", "INT64": "q"}
_CODES |= {f"U{name}": code.upper() for name, code in _CODES.items()}
_FORMATS = {name: f">{code}" for name, code in _CODES.items()}
_FORMATS |= {f"S{name}": f"<{code}" for name, code in _CODES.items() if "INT8" not in name}
_FORMATS |= {"IFP32": ">f", "IFP64": ">d", "SFP32": "<f", "SFP64": "<d"}


@dataclass(frozen=True)
class ReceivedDataSet:
    """A data set that a client has sent. It has the same form as for NumberFormat.encode()."""

    numbers: list[float]
    """With the scale and the offset of their dimension. nan stands for a missing number."""
    data_set: DataSet


@dataclass(frozen=True)
class DataSetParameter:
    """A list of numbers that describes itself. The value is a ReceivedDataSet.

    The parts that a client sends for other purposes, such as notes and traces, are ignored. If
    there is a checksum, it has to fit.
    """

    several: bool = False
    """Whether a data set can have several curves. Then the value is a list, with one for each."""
    optional: bool = False

    @property
    def syntax(self) -> str:
        return "<dif_expression>"

    def parse(self, text: str) -> ReceivedDataSet | list[ReceivedDataSet]:
        if not text.startswith("("):
            raise ScpiError(-104, "a data set is needed")
        root = _Reader(text).read()
        if not root.children or root.children[0].name not in split_mnemonic("DIF"):
            raise ScpiError(-171, "a data set starts with DIF")
        try:
            curves = [_convert(root, data) for data in root.find_all("DATA") if data.has("CURVe")]
            if not curves or (len(curves) > 1 and not self.several):
                raise ValueError(f"the data set has {len(curves)} curves")
        except (ValueError, OverflowError) as error:
            raise ScpiError(-224, str(error)) from None
        return curves if self.several else curves[0]


@dataclass
class _Node:
    """A block such as DIMension=X(...), or a keyword with its values."""

    name: str
    label: str = ""
    values: list[str] = field(default_factory=list)
    children: list["_Node"] = field(default_factory=list)

    def find_all(self, name: str) -> Iterator["_Node"]:
        return (child for child in self.children if child.name in split_mnemonic(name))

    def find(self, name: str) -> "_Node":
        """Return the first child with this name, or an empty one."""
        return next(self.find_all(name), _Node(name))

    def has(self, name: str) -> bool:
        return any(self.find_all(name))

    def read_word(self, name: str, default: str) -> str:
        return self._read(name, default).upper()

    def read_text(self, name: str) -> str:
        return Text().parse(self._read(name, '""'))

    def read_number(self, name: str) -> float | None:
        values = self.find(name).values
        return Number().parse(values[0]) if values else None

    def _read(self, name: str, default: str) -> str:
        values = self.find(name).values
        return values[0] if values else default


class _Reader:
    """Splits the text into blocks and keywords, without knowing what they mean."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._position = 0

    def read(self) -> _Node:
        root = _Node("")
        self._skip()
        root.children = self._read_children(1)
        if self._next:
            raise self._error()
        return root

    def _error(self) -> ScpiError:
        return ScpiError(-171, f"the data set is wrong at character {self._position + 1}")

    @property
    def _next(self) -> str:
        """The next character after the white space, or an empty text at the end."""
        while self._text[self._position : self._position + 1] in tuple(WHITE_SPACE):
            self._position += 1
        return self._text[self._position : self._position + 1]

    def _skip(self) -> None:
        self._position += 1

    def _match(self, pattern: re.Pattern[str]) -> str:
        match = pattern.match(self._text, self._position) if self._next else None
        if not match:
            raise self._error()
        self._position = match.end()
        return match[0]

    def _read_children(self, depth: int) -> list[_Node]:
        """Read everything up to the closing parenthesis."""
        if depth > _MAX_DEPTH:
            raise self._error()
        children = []
        while self._next != ")":
            node = _Node(self._match(_WORD).upper())
            if self._next == "=":
                self._skip()
                node.label = self._match(_WORD).upper()
            if self._next == "(":
                self._skip()
                node.children = self._read_children(depth + 1)
            else:
                node.values.append(self._read_value())
                while self._next == ",":
                    self._skip()
                    node.values.append(self._read_value())
            children.append(node)
        self._skip()
        return children

    def _read_value(self) -> str:
        char = self._next
        if char and char in "\"'":
            text = self._match(_STRING)
            # A doubled quote stands for the quote itself
            while self._text[self._position : self._position + 1] == char:
                text += self._match(_STRING)
            return text
        start = self._position
        if re.match("#[0-9]", self._text[start : start + 2]):
            self._position = find_block_end(self._text, start)
            return self._text[start : self._position]
        return self._match(_NUMBER)


@dataclass
class _Column:
    """How to get the values of one dimension from the numbers in the data set."""

    dimension: Dimension
    scale: float
    offset: float
    size: int | None
    encoding: str
    special_values: dict[float, float]

    def convert(self, number: float) -> float:
        number = self.special_values.get(number, number)
        return number * self.scale + self.offset


def _convert(root: _Node, data: _Node) -> ReceivedDataSet:
    """Return the curve of this DATA block."""
    curves = list(data.find_all("CURVe"))
    if len(curves) > 1:
        raise ValueError("each DATA needs its own CURVe")
    curve, delta, identity = curves[0], data.find("DELTa"), root.find("IDENtify")
    changes = {node.label: node for node in delta.find_all("DIMension")}
    columns = [
        _read_dimension(node, changes.get(node.label, _Node("")), root.find("ENCode"))
        for node in root.find_all("DIMension")
    ]
    data_set = DataSet(
        tuple(column.dimension for column in columns),
        name=identity.read_text("NAME"),
        # What comes first applies
        time=_read_time(_Node("", children=[*delta.children, *identity.children])),
        curve=curve.read_text("NAME"),
    )
    explicit = [column for column in columns if column.dimension.step is None]
    _check_sum(curve)
    values = _read_values(curve.find("VALues").values, {column.encoding for column in explicit})
    sizes = data_set.find_sizes(len(values))
    if any(column.size not in (None, size) for column, size in zip(columns, sizes, strict=True)):
        raise ValueError("SIZE does not fit the number of values")
    if root.find("ORDer").read_word("BY", "TUPL") in split_mnemonic("DIMension"):
        points = len(values) // len(explicit)
        values = [number for point in range(points) for number in values[point::points]]
    numbers = [
        explicit[index % len(explicit)].convert(number) for index, number in enumerate(values)
    ]
    return ReceivedDataSet(numbers, data_set)


def _read_dimension(node: _Node, change: _Node, encode: _Node) -> _Column:
    # What comes first applies
    merged = _Node("", children=[*change.children, *node.children])
    encoding = _Node("", children=[*node.find("ENCode").children, *encode.children])
    scale, offset = merged.read_number("SCALe"), merged.read_number("OFFSet")
    scale = 1.0 if scale is None else scale
    offset = 0.0 if offset is None else offset
    number = merged.read_number("SIZE")
    size = None if number is None else round(number)
    unit, name = node.read_text("UNITs"), node.read_text("NAME")
    kind = node.read_word("TYPE", "")
    if kind in split_mnemonic("IMPLicit"):
        # The standard counts from 1
        start = float(Decimal(str(offset)) + Decimal(str(scale)))
        dimension = Dimension(node.label, unit, name, start, scale, size)
    elif kind in split_mnemonic("EXPLicit"):
        dimension = Dimension(node.label, unit, name)
    else:
        raise ValueError(f"the TYPE of {node.label} is missing")
    special_values = {_NOT_A_NUMBER: math.nan, 9.9e37: math.inf, -9.9e37: -math.inf}
    for keyword, value in ("NVALue", math.nan), ("ORANge", math.inf), ("URANge", -math.inf):
        special_value = encoding.read_number(keyword)
        if special_value is not None:
            special_values[special_value] = value
    encoding_name = encoding.read_word("FORMat", "INT8")
    return _Column(dimension, scale, offset, size, encoding_name, special_values)


def _check_sum(curve: _Node) -> None:
    checksum = curve.read_number("CSUM")
    kind = curve.read_word("CTYPe", "CRC16")
    if checksum is None or kind == "NONE":
        return
    data = b"".join(
        Block().parse(text) if _is_block(text) else text.encode("latin-1", "replace")
        for text in curve.find("VALues").values
    )
    if not has_checksum(data, kind, round(checksum)):
        raise ScpiError(-230, "the checksum of the data set is wrong")


def _is_block(text: str) -> bool:
    return re.match("#[0-9]", text) is not None


def _read_values(texts: list[str], encodings: set[str]) -> list[float]:
    numbers: list[float] = []
    for text in texts:
        if not _is_block(text):
            numbers.append(_NOT_A_NUMBER if _is_not_a_number(text) else Number().parse(text))
            continue
        if len(encodings) > 1:
            raise ValueError("all dimensions need the same FORMat")
        name = next(iter(encodings))
        if name not in _FORMATS:
            raise ValueError(f"there is no FORMat {name} for a block")
        content = Block().parse(text)
        if len(content) % struct.calcsize(_FORMATS[name]):
            raise ScpiError(-161, f"the numbers have the format {name}")
        numbers.extend(number for (number,) in struct.iter_unpack(_FORMATS[name], content))
    return numbers


def _is_not_a_number(text: str) -> bool:
    try:
        return float(text) == _NOT_A_NUMBER
    except ValueError:
        return False


def _read_time(identity: _Node) -> datetime | None:
    date = [round(Number().parse(value)) for value in identity.find("DATE").values[:3]]
    if not date:
        return None
    if len(date) < 3:
        raise ValueError("DATE needs a year, a month and a day")
    time = [Number().parse(value) for value in identity.find("TIME").values[:3]]
    units = ("hours", "minutes", "seconds")
    return datetime(date[0], date[1], date[2]) + timedelta(**dict(zip(units, time, strict=False)))
