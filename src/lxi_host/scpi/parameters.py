"""The types of command parameters. Each turns the text of a parameter into a Python value."""

import math
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol

from ..clock import format_time
from ..timestamps import TimeSeries, Timestamped
from .calculations import calculate
from .errors import ScpiError
from .parser import MAX_MNEMONIC_LENGTH
from .quantities import LOGARITHMIC_UNITS, convert, find_related_units, normalize_unit

if TYPE_CHECKING:
    from .steps import Step

_NUMBER = re.compile(
    r"""
    (?P<sign>[+-]?)
    (?P<mantissa>\d+\.?\d*|\.\d+)
    (?:[\x00-\x20]*E[\x00-\x20]*(?P<exponent>[+-]?\d+))?
    [\x00-\x20]*
    (?P<suffix>(?:[A-Z/][A-Z0-9/.-]*)?)
    """,
    re.VERBOSE | re.ASCII,
)
_NON_DECIMAL = re.compile("#([HQB])([0-9A-F]+)")
_BASES = {"H": 16, "Q": 8, "B": 2}
_STRING = re.compile(r"\"(?:[^\"]|\"\")*\"|'(?:[^']|'')*'")
_CHARACTER_DATA = re.compile(r"[A-Z]\w*", re.ASCII | re.IGNORECASE)
LIMIT = 9.9e37
_MAX_DIGITS = 255
_MAX_EXPONENT = 32000
_MAX_SUFFIX_LENGTH = 12
# M is milli, and MA is mega. For hertz and ohm, M is mega too (IEEE 488.2, chapter 7.7.3.4).
_MULTIPLIERS = {
    "EX": "1E18",
    "PE": "1E15",
    "T": "1E12",
    "G": "1E9",
    "MA": "1E6",
    "K": "1E3",
    "": "1",
    "M": "1E-3",
    "U": "1E-6",
    "N": "1E-9",
    "P": "1E-12",
    "F": "1E-15",
    "A": "1E-18",
}
_UNITS_WITHOUT_MULTIPLIER = LOGARITHMIC_UNITS | {"DB", "PCT", "PPM", "CEL", "FAR", "MIN", "HR"}
# A limit still counts as valid after it was converted into another unit and back
_TOLERANCE = 1e-12


class Parameter(Protocol):
    """What the command needs to know about one of its parameters."""

    @property
    def optional(self) -> bool:
        """Whether the client can leave it out."""

    @property
    def syntax(self) -> str:
        """How the parameter is described to clients, such as <numeric_value> or ON|OFF."""

    def parse(self, text: str) -> object:
        """Return the value, or raise a ScpiError if the text is not valid."""


def split_mnemonic(mnemonic: str) -> tuple[str, str]:
    """Return the short and the long form of a word such as VOLTage, both in upper case."""
    match = re.fullmatch(r"([A-Z]+)[a-z]*(\d*)", mnemonic, re.ASCII)
    if not match:
        raise ValueError(f"{mnemonic!r} must be in the form VOLTage")
    if len(mnemonic) > MAX_MNEMONIC_LENGTH:
        raise ValueError(f"{mnemonic} is longer than {MAX_MNEMONIC_LENGTH} characters")
    return match[1] + match[2], mnemonic.upper()


@dataclass(frozen=True)
class Number:
    """A decimal number, with an optional unit such as W. The value is in that unit.

    Clients can also use a related unit, and the value is converted: W and DBM, V and DBV, A and
    DBA, K, CEL and FAR, RAD and DEG, or S, MIN and HR. If the instrument has an impedance, V and W
    are related too. Set is_difference for a number such as the width of a step, because 5 K more
    is not the same as 5 K.

    The client can write MINimum, MAXimum and DEFault if the matching value is given here. It can
    also write INFinity if the maximum is math.inf, NINFinity if the minimum is -math.inf, and NAN
    if allow_nan is True. With a step, it can write UP and DOWN. Calculations such as (MAX/2) work
    too.
    """

    unit: str = ""
    minimum: float | None = None
    maximum: float | None = None
    default: float | None = None
    optional: bool = False
    allow_nan: bool = False
    step: "Step | None" = None
    is_difference: bool = False

    @property
    def syntax(self) -> str:
        return "<numeric_value>"

    def parse(self, text: str, unit: str | None = None, impedance: float | None = None) -> float:
        """Return the value. The unit is the one of a number without a unit, if it is another.

        The impedance is for the conversion between power and voltage.
        """
        text = text.upper()
        unit = normalize_unit(self.unit) if unit is None else unit
        if match := _NUMBER.fullmatch(text):
            number, unit = self._read(unit, impedance, **match.groupdict(default="0"))
        elif match := _NON_DECIMAL.fullmatch(text):
            number = _read_non_decimal(match[1], match[2])
        elif text.startswith("("):
            number = calculate(text, lambda name: self._find_term(name, unit, impedance))
        elif text == "NAN" and self.allow_nan:
            return math.nan
        else:
            value = self._named_value(text)
            return value if math.isinf(value) else self._check(value, text)
        return self.convert(number, unit, text, impedance)

    def convert(
        self, number: Decimal, unit: str, text: str, impedance: float | None = None
    ) -> float:
        """Convert a number of the client from this unit into the own one, and check the limits."""
        own_unit = normalize_unit(self.unit)
        infinity = math.copysign(math.inf, number)
        if abs(float(number)) == LIMIT and infinity in (self.minimum, self.maximum):
            # SCPI writes infinity this way
            return infinity
        if unit == own_unit:
            return self._check(float(number), text)
        try:
            value = float(convert(number, unit, own_unit, impedance))
        except ArithmeticError:
            raise ScpiError(-222, text) from None
        for limit in (self.minimum, self.maximum):
            if limit is not None and math.isclose(value, limit, rel_tol=_TOLERANCE):
                return limit
        return self._check(value, text)

    def _check(self, value: float, text: str) -> float:
        minimum = -LIMIT if self.minimum is None else max(self.minimum, -LIMIT)
        maximum = LIMIT if self.maximum is None else min(self.maximum, LIMIT)
        # Not a number is refused too
        if not minimum <= value <= maximum:
            raise ScpiError(-222, text)
        return value

    def _read(
        self,
        unit: str,
        impedance: float | None,
        sign: str,
        mantissa: str,
        exponent: str,
        suffix: str,
    ) -> tuple[Decimal, str]:
        """Return the number and its unit. The given one applies if there is no suffix."""
        # Without the leading zeros, because int() and some versions of Decimal refuse long numbers
        whole, _, fraction = mantissa.partition(".")
        digits = (whole + fraction).lstrip("0") or "0"
        if len(digits) > _MAX_DIGITS:
            raise ScpiError(-124)
        power = exponent.lstrip("+-").lstrip("0") or "0"
        if len(power) > len(str(_MAX_EXPONENT)) or int(power) > _MAX_EXPONENT:
            raise ScpiError(-123, exponent)
        shift = (-int(power) if exponent.startswith("-") else int(power)) - len(fraction)
        # Decimal gives exactly 0.02 for 20 mW, and float could give a neighbour of it
        number = Decimal(f"{sign}{digits}E{shift}")
        suffix = normalize_unit(suffix)
        if not self.is_difference:
            for related_unit in find_related_units(unit, impedance):
                if _split_suffix(suffix, related_unit) is not None:
                    unit = related_unit
                    break
        return number * _multiplier(suffix, unit), unit

    def find_limit(self, name: str) -> float:
        """Return the value of MINimum, MAXimum or DEFault, or raise a ScpiError."""
        value = self._find_name(name.upper())
        if value is None:
            raise ScpiError(-108, name)
        return value

    def _find_term(self, name: str, unit: str, impedance: float | None) -> Decimal:
        """Return the value of MINimum, MAXimum or DEFault in this unit, for a calculation."""
        value = self._find_name(name)
        if value is None:
            raise ScpiError(-171, name)
        number = Decimal(str(value))
        own_unit = normalize_unit(self.unit)
        return number if unit == own_unit else convert(number, own_unit, unit, impedance)

    def _find_name(self, text: str) -> float | None:
        names = {
            "MINimum": self.minimum,
            "MAXimum": self.maximum,
            "DEFault": self.default,
            "INFinity": self.maximum if self.maximum == math.inf else None,
            "NINFinity": self.minimum if self.minimum == -math.inf else None,
        }
        for name, value in names.items():
            if text in split_mnemonic(name):
                return value
        return None

    def _named_value(self, text: str) -> float:
        value = self._find_name(text)
        if value is not None:
            return value
        if text[0] in "\"'":
            raise ScpiError(-158, text)
        if _CHARACTER_DATA.fullmatch(text):
            raise ScpiError(-148, text)
        raise ScpiError(-120, text)


def _read_non_decimal(base: str, digits: str) -> Decimal:
    if len(digits) > _MAX_DIGITS:
        raise ScpiError(-124)
    try:
        return Decimal(int(digits, _BASES[base]))
    except ValueError:
        raise ScpiError(-121, digits) from None


def _multiplier(suffix: str, unit: str) -> Decimal:
    if not suffix:
        return Decimal(1)
    if len(suffix) > _MAX_SUFFIX_LENGTH:
        raise ScpiError(-134, suffix)
    if not unit:
        raise ScpiError(-138, suffix)
    prefix = _split_suffix(suffix, unit)
    if prefix is None:
        raise ScpiError(-131, suffix)
    if prefix == "M" and unit in ("HZ", "OHM"):
        prefix = "MA"
    return Decimal(_MULTIPLIERS[prefix])


def _split_suffix(suffix: str, unit: str) -> str | None:
    """Return the multiplier before the unit, or None if the suffix is not for this unit."""
    if not suffix.endswith(unit):
        return None
    prefix = suffix.removesuffix(unit)
    if prefix not in _MULTIPLIERS or (prefix and unit in _UNITS_WITHOUT_MULTIPLIER):
        return None
    return prefix


@dataclass(frozen=True)
class Boolean:
    """ON, OFF or a number. Every number that does not round to 0 means ON."""

    optional: bool = False

    @property
    def syntax(self) -> str:
        return "<Boolean>"

    def parse(self, text: str) -> bool:
        if text.upper() in ("ON", "OFF"):
            return text.upper() == "ON"
        if _CHARACTER_DATA.fullmatch(text):
            raise ScpiError(-141, text)
        return abs(Number().parse(text)) >= 0.5


class Word(str):
    """A word such as FIXed. As an answer, it is sent in its short form, here FIX."""

    @property
    def short(self) -> str:
        return split_mnemonic(self)[0]


class Choice:
    """One of several words, given in the form FIXed. The value is the word as given here."""

    def __init__(self, *words: str, optional: bool = False) -> None:
        self.optional = optional
        self._words: dict[str, Word] = {}
        for word in words:
            for form in set(split_mnemonic(word)):
                if form in self._words:
                    raise ValueError(f"{word} and {self._words[form]} are both written {form}")
                self._words[form] = Word(word)

    @property
    def syntax(self) -> str:
        return "|".join(dict.fromkeys(self._words.values()))

    def parse(self, text: str) -> Word:
        if text.upper() not in self._words:
            raise ScpiError(-141 if _CHARACTER_DATA.fullmatch(text) else -104, text)
        return self._words[text.upper()]


class Name:
    """A name that a client gives to something. Upper and lower case are the same."""

    optional = False

    @property
    def syntax(self) -> str:
        return "<name>"

    def parse(self, text: str) -> str:
        if not _CHARACTER_DATA.fullmatch(text):
            raise ScpiError(-104, text)
        if len(text) > MAX_MNEMONIC_LENGTH:
            raise ScpiError(-144, text)
        return text.upper()


@dataclass(frozen=True)
class Text:
    """A string in single or double quotes."""

    optional: bool = False

    @property
    def syntax(self) -> str:
        return "<string>"

    def parse(self, text: str) -> str:
        if not _STRING.fullmatch(text):
            raise ScpiError(-151 if text[0] in "\"'" else -104, text)
        quote = text[0]
        return text[1:-1].replace(quote * 2, quote)


@dataclass(frozen=True)
class Block:
    """Binary data such as #15Hello. The value is of the type bytes."""

    optional: bool = False

    @property
    def syntax(self) -> str:
        return "<block>"

    def parse(self, text: str) -> bytes:
        if not re.match("#[0-9]", text):
            raise ScpiError(-104, text)
        digits = int(text[1])
        length, data = text[2 : 2 + digits], text[2 + digits :]
        # The length can be left out, with 0 as the number of its digits
        if digits and length != str(len(data)).zfill(digits):
            raise ScpiError(-161, text)
        return data.encode("latin-1", "replace")


class ArbitraryText(str):
    """An answer that can contain any ASCII character except a newline.

    The client can't tell where it ends, so it has to be the last answer of a message.
    """


class Expression(str):
    """An answer in parentheses that can contain a block. Each character stands for one byte."""


def quote(text: str) -> str:
    """Return the text as a string in double quotes, for the answer of a query."""
    return '"' + text.replace('"', '""') + '"'


def format_value(value: object) -> str:
    """Format what a query returned. A str is sent as it is, so quote it first if necessary.

    Each character of the result stands for one byte.
    """
    if isinstance(value, Word):
        return value.short
    if isinstance(value, Expression):
        return value
    if isinstance(value, str):
        # Only a block can contain other characters
        return value.encode("ascii", "replace").decode("ascii")
    if isinstance(value, (bytes, bytearray)):
        length = str(len(value))
        return f"#{len(length)}{length}{value.decode('latin-1')}"
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (float, Decimal)):
        if math.isnan(value):
            return "9.91E+37"
        if math.isinf(value):
            return "9.9E+37" if value > 0 else "-9.9E+37"
        mantissa, *exponent = str(value).upper().split("E")
        if exponent and "." not in mantissa:
            mantissa += ".0"
        return "E".join([mantissa, *exponent])
    if isinstance(value, Timestamped):
        return format_value((value.value, format_time(value.time)))
    if isinstance(value, TimeSeries):
        times = format_time(value.time), format_time(value.interval)
        return format_value((*times, *value.values))
    if isinstance(value, (list, tuple)):
        return ",".join(format_value(item) for item in value)
    raise TypeError(f"A query can't return {type(value).__name__}")
