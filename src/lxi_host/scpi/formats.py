"""The format of numbers in answers, as text or as binary data (SCPI-99, chapter 9)."""

import math
import re
import struct
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from .datasets import Curve, DataSet, format_curves
from .errors import ScpiError
from .parameters import LIMIT, Block, Boolean, Choice, Number, Word, format_value
from .quantities import normalize_unit

if TYPE_CHECKING:
    from .instrument import Context, Instrument

_ASCII = Word("ASCii")
_REAL = Word("REAL")
_NORMAL = Word("NORMal")
_SWAPPED = Word("SWAPped")
# The codes of the module struct by the number of bits
_BLOCK_CODES = {
    "INTeger": {16: "h", 8: "b", 32: "i"},
    "UINTeger": {16: "H", 8: "B", 32: "I", 64: "Q"},
    "REAL": {64: "d", 32: "f"},
}
# The prefix, and the format for the digits
_DATA_SET_CODES = {"INTeger": "INT", "UINTeger": "UINT", "REAL": "FP"}
_DIGIT_FORMATS = {"BINary": ("#B", "b"), "OCTal": ("#Q", "o"), "HEXadecimal": ("#H", "X")}
_MAX_DIGITS = {"ASCii": 17, "BINary": 64, "OCTal": 22, "HEXadecimal": 16}


class NumberFormat:
    """How one client wants to get lists of numbers. It sets this with the FORMat commands."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.type: Word = _ASCII
        self.length: int = 0
        self.byte_order = _NORMAL
        self.has_data_sets = False

    def set_type(self, name: Word, length: int | None) -> None:
        """Set the type and its length, which is in bits for the binary types, or else in digits."""
        if name in _BLOCK_CODES:
            lengths = _BLOCK_CODES[name]
            # The first one is the default
            length = next(iter(lengths)) if length is None else length
            if length not in lengths:
                raise ScpiError(-224, f"{length} bits")
        else:
            length = length or 0
            if not 0 <= length <= _MAX_DIGITS[name]:
                raise ScpiError(-222, f"{length} digits")
        self.type, self.length = name, length

    def encode(self, numbers: Iterable[float], data_set: DataSet | None = None) -> str | bytes:
        """Return the answer with these numbers, in the format that the client has chosen.

        The data set describes them for the clients that have sent FORMat:DINTerchange ON.
        """
        numbers = list(numbers)
        if data_set is None:
            return self._encode(numbers)
        return self.encode_curves([(numbers, data_set)])

    def encode_curves(self, curves: Iterable[tuple[Iterable[float], DataSet]]) -> str | bytes:
        """Return the answer with several lists of numbers, each with its own data set.

        The data sets must have the same name and dimensions. Only the start, the step and the
        size, the time and the name of the curve can be different. Clients that have not sent
        FORMat:DINTerchange ON get the numbers of all curves as one list.
        """
        lists = [(list(numbers), data_set) for numbers, data_set in curves]
        if not self.has_data_sets:
            return self._encode([number for numbers, _ in lists for number in numbers])
        return format_curves(
            [
                Curve(data_set, format_value(self._encode(numbers)), len(numbers))
                for numbers, data_set in lists
            ],
            self._data_set_encoding,
        )

    @property
    def _data_set_encoding(self) -> str:
        """The name of the format in a data set."""
        if self.type not in _BLOCK_CODES:
            return "ASC"
        name = f"{_DATA_SET_CODES[self.type]}{self.length}"
        if self.byte_order == _SWAPPED and self.length > 8:
            return f"S{name}"
        return f"I{name}" if self.type == _REAL else name

    def _encode(self, numbers: list[float]) -> str | bytes:
        if self.type in _BLOCK_CODES:
            return self._pack(numbers)
        if self.type in _DIGIT_FORMATS:
            prefix, digits = _DIGIT_FORMATS[self.type]
            return ",".join(
                f"{prefix}{_round(number, 64):0{self.length}{digits}}" for number in numbers
            )
        if not self.length:
            return format_value(numbers)
        return ",".join(
            f"{number:.{self.length - 1}E}" if math.isfinite(number) else format_value(number)
            for number in numbers
        )

    def _pack(self, numbers: list[float]) -> bytes:
        code = self._code
        if self.type == _REAL:
            values: list[float] = numbers
        else:
            values = [_round(number, self.length, is_signed=code.islower()) for number in numbers]
        try:
            return struct.pack(f"{self._order}{len(values)}{code}", *values)
        except OverflowError:
            raise ScpiError(-222, f"a number needs more than {self.length} bits") from None

    def decode(self, data: bytes) -> list[float]:
        """Return the numbers in a block that the client has sent in this format."""
        if self.type not in _BLOCK_CODES:
            raise ScpiError(-168, f"the format is {self.type.short}")
        if len(data) % (self.length // 8):
            raise ScpiError(-161, f"the numbers have {self.length} bits")
        return [number for (number,) in struct.iter_unpack(self._order + self._code, data)]

    @property
    def _code(self) -> str:
        return _BLOCK_CODES[self.type][self.length]

    @property
    def _order(self) -> str:
        return "<" if self.byte_order == _SWAPPED else ">"


def _round(number: float, bits: int, *, is_signed: bool = False) -> int:
    first, last = (-(1 << bits - 1), (1 << bits - 1) - 1) if is_signed else (0, (1 << bits) - 1)
    value = round(number) if math.isfinite(number) else last + 1
    if not first <= value <= last:
        raise ScpiError(-222, f"{number} does not fit into the format")
    return value


@dataclass(frozen=True)
class Numbers:
    """Any number of numbers, as the last parameter of a command. The value is a list of float.

    The client sends them as text, such as 1,2.5,3, or as a block in the format that it has chosen
    with the FORMat commands.
    """

    unit: str = ""
    minimum: float | None = None
    maximum: float | None = None
    optional: bool = False

    @property
    def syntax(self) -> str:
        return "<numeric_value>{,<numeric_value>}"

    def parse(
        self, text: str, unit: str | None = None, impedance: float | None = None
    ) -> list[float]:
        return [Number(self.unit, self.minimum, self.maximum).parse(text, unit, impedance)]

    def parse_all(
        self,
        texts: list[str],
        number_format: NumberFormat,
        unit: str,
        impedance: float | None = None,
    ) -> list[float]:
        """Return the numbers. The unit is the one of a number without a unit."""
        if len(texts) > 1 or not re.match("#[0-9]", texts[0]):
            return [number for text in texts for number in self.parse(text, unit, impedance)]
        numbers = number_format.decode(Block().parse(texts[0]))
        if unit != normalize_unit(self.unit):
            item = Number(self.unit, self.minimum, self.maximum)
            return [
                item.convert(Decimal(number), unit, str(number), impedance) for number in numbers
            ]
        minimum = -LIMIT if self.minimum is None else self.minimum
        maximum = LIMIT if self.maximum is None else self.maximum
        for number in numbers:
            # Not a number is refused too
            if not minimum <= number <= maximum:
                raise ScpiError(-222, str(number))
        return numbers


def add_format_commands(instrument: "Instrument", *, data_sets: bool = False) -> None:
    """Add the FORMat commands, with which each client chooses how it gets lists of numbers.

    The queries of the program have to return context.format.encode(numbers) then. A client that
    sends *RST gets text again.

    With data_sets=True, clients can also ask for the units and more with FORMat:DINTerchange ON.
    The queries have to describe the numbers for this: context.format.encode(numbers, data_set).
    """

    types = Choice(*_BLOCK_CODES, *_MAX_DIGITS)

    @instrument.command("FORMat[:DATA]", types, Number(optional=True))
    async def set_type(context: "Context", name: Word, length: float | None = None) -> None:
        context.format.set_type(name, None if length is None else round(length))

    @instrument.command("FORMat[:DATA]?")
    async def get_type(context: "Context") -> tuple[Word, int]:
        return context.format.type, context.format.length

    @instrument.command("FORMat:BORDer", Choice(_NORMAL, _SWAPPED))
    async def set_byte_order(context: "Context", order: Word) -> None:
        context.format.byte_order = order

    @instrument.command("FORMat:BORDer?")
    async def get_byte_order(context: "Context") -> Word:
        return context.format.byte_order

    if not data_sets:
        return

    @instrument.command("FORMat:DINTerchange", Boolean())
    async def set_data_sets(context: "Context", is_enabled: bool) -> None:
        context.format.has_data_sets = is_enabled

    @instrument.command("FORMat:DINTerchange?")
    async def has_data_sets(context: "Context") -> bool:
        return context.format.has_data_sets
