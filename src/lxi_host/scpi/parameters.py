"""The types of command parameters. Each turns the text of a parameter into a Python value."""

import math
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol

from ..clock import format_time
from ..timestamps import TimeSeries, Timestamped
from .calculations import calculate
from .errors import ScpiError
from .parser import MAX_MNEMONIC_LENGTH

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
# The linear unit, the value of 0 dB in it, and the factor: 10 for a power, 20 for an amplitude
_LOGARITHMIC_UNITS = {
    "DBM": ("W", "1E-3", 10),
    "DBW": ("W", "1", 10),
    "DBUW": ("W", "1E-6", 10),
    "DBV": ("V", "1", 20),
    "DBMV": ("V", "1E-3", 20),
    "DBUV": ("V", "1E-6", 20),
}
_UNITS_WITHOUT_MULTIPLIER = {*_LOGARITHMIC_UNITS, "DB", "PCT", "PPM"}


class Parameter(Protocol):
    """What the command needs to know about one of its parameters."""

    @property
    def optional(self) -> bool:
        """Whether the client can leave it out."""

    @property
    def syntax(self) -> str:
        """How the parameter is described to clients, such as <numeric_value> or ON|OFF."""

    def parse(self, text: str) -> Any:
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

    If the unit is logarithmic, such as DBM, clients can also use the linear one, such as W. The
    value is still in the logarithmic unit.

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

    @property
    def syntax(self) -> str:
        return "<numeric_value>"

    def parse(self, text: str) -> float:
        text = text.upper()
        if match := _NUMBER.fullmatch(text):
            value = self._read(**match.groupdict(default="0"))
        elif match := _NON_DECIMAL.fullmatch(text):
            value = _read_non_decimal(match[1], match[2])
        elif text.startswith("("):
            value = float(calculate(text, self._find_term))
        elif text == "NAN" and self.allow_nan:
            return math.nan
        elif math.isinf(value := self._named_value(text)):
            return value
        if abs(value) == LIMIT and math.copysign(math.inf, value) in (self.minimum, self.maximum):
            # SCPI writes infinity this way
            return math.copysign(math.inf, value)
        if (
            abs(value) > LIMIT
            or (self.minimum is not None and value < self.minimum)
            or (self.maximum is not None and value > self.maximum)
        ):
            raise ScpiError(-222, text)
        return value

    def _read(self, sign: str, mantissa: str, exponent: str, suffix: str) -> float:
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
        # IEEE 488.2 has both names for the same unit
        unit = self.unit.upper().replace("DBMW", "DBM")
        suffix = suffix.replace("DBMW", "DBM")
        if unit in _LOGARITHMIC_UNITS and suffix not in ("", unit):
            linear_unit, reference, factor = _LOGARITHMIC_UNITS[unit]
            ratio = number * _multiplier(suffix, linear_unit) / Decimal(reference)
            if ratio <= 0:
                raise ScpiError(-222, f"the number of {linear_unit} must be above 0")
            return float(factor * ratio.log10())
        return float(number * _multiplier(suffix, unit))

    def find_limit(self, name: str) -> float:
        """Return the value of MINimum, MAXimum or DEFault, or raise a ScpiError."""
        value = self._find_name(name.upper())
        if value is None:
            raise ScpiError(-108, name)
        return value

    def _find_term(self, name: str) -> Decimal:
        """Return the value of MINimum, MAXimum or DEFault in a calculation."""
        value = self._find_name(name)
        if value is None:
            raise ScpiError(-171, name)
        return Decimal(str(value))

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


def _read_non_decimal(base: str, digits: str) -> float:
    if len(digits) > _MAX_DIGITS:
        raise ScpiError(-124)
    try:
        return float(int(digits, _BASES[base]))
    except ValueError:
        raise ScpiError(-121, digits) from None


def _multiplier(suffix: str, unit: str) -> Decimal:
    if not suffix:
        return Decimal(1)
    if len(suffix) > _MAX_SUFFIX_LENGTH:
        raise ScpiError(-134, suffix)
    if not unit:
        raise ScpiError(-138, suffix)
    prefix = suffix.removesuffix(unit)
    if (
        not suffix.endswith(unit)
        or prefix not in _MULTIPLIERS
        or (prefix and unit in _UNITS_WITHOUT_MULTIPLIER)
    ):
        raise ScpiError(-131, suffix)
    if prefix == "M" and unit in ("HZ", "OHM"):
        prefix = "MA"
    return Decimal(_MULTIPLIERS[prefix])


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


def quote(text: str) -> str:
    """Return the text as a string in double quotes, for the answer of a query."""
    return '"' + text.replace('"', '""') + '"'


def format_value(value: Any) -> str:
    """Format what a query returned. A str is sent as it is, so quote it first if necessary.

    Each character of the result stands for one byte.
    """
    if isinstance(value, Word):
        return value.short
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
