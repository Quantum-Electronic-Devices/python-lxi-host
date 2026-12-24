"""The commands with which each client chooses its units (SCPI-99, chapter 25)."""

import math
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from .formats import Numbers
from .parameters import Choice, Number, Parameter, Word, format_value
from .quantities import convert, find_quantity, find_related_units, normalize_unit

if TYPE_CHECKING:
    from .instrument import Context, Instrument

# Other names of the units. The ones for the time are the only ones that UNIT:TIME knows.
_ALIASES = {
    "POWer": {"WATT": "W", "DBMW": "DBM"},
    "VOLTage": {"VOLT": "V"},
    "TEMPerature": {"C": "CEL", "F": "FAR"},
}
_TIMES = {"HOUR": "HR", "MINute": "MIN", "SECond": "S"}
# More digits only show how inexact a float is
_DIGITS = 15


class Units:
    """The units in which one client writes and reads numbers without a unit."""

    def __init__(self, defaults: Mapping[str, str] | None = None) -> None:
        self._defaults = {} if defaults is None else defaults
        """The units that apply until the client chooses, by the quantity."""
        self._chosen: dict[str, str] = {}

    def reset(self) -> None:
        self._chosen.clear()

    def choose(self, quantity: str, unit: str) -> None:
        self._chosen[quantity] = unit

    def find(self, unit: str) -> str:
        """Return the unit that the client uses instead of this one."""
        unit = normalize_unit(unit)
        quantity = find_quantity(unit)
        if quantity is None:
            return unit
        return self._chosen.get(quantity) or self._defaults.get(quantity, unit)

    def convert(self, value: float | Decimal, unit: str) -> float | Decimal:
        """Convert a number for an answer from this unit into the one of the client."""
        unit = normalize_unit(unit)
        target = self.find(unit)
        if target == unit or not math.isfinite(value):
            return value
        return float(f"{convert(Decimal(str(value)), unit, target):.{_DIGITS}g}")

    def parse(self, parameters: Sequence[Parameter], texts: list[str]) -> list[Any]:
        """Return the values of the parameters, in the units of the program."""
        return [
            parameter.parse(text, self.find(parameter.unit))
            if isinstance(parameter, Number) and not parameter.is_difference
            else parameter.parse(text)
            for parameter, text in zip(parameters, texts, strict=False)
        ]

    def convert_answer(self, answer: Any, parameters: Sequence[Parameter]) -> Any:
        """Convert the numbers in the answer to the query of a setting with these parameters."""
        return self._change(answer, parameters, self.convert)

    def add_suffixes(self, answer: Any, parameters: Sequence[Parameter]) -> Any:
        """Write the unit after the numbers of an answer that are in the units of the program.

        Then the client can send them back, whatever units it has chosen.
        """
        return self._change(answer, parameters, self._add_suffix)

    def _add_suffix(self, value: float | Decimal, unit: str) -> Any:
        quantity = find_quantity(normalize_unit(unit))
        return f"{format_value(value)} {unit}" if quantity in self._defaults else value

    def _change(
        self,
        answer: Any,
        parameters: Sequence[Parameter],
        change: Callable[[float | Decimal, str], Any],
    ) -> Any:
        """Return the answer with the result of the function for each number that has a unit."""
        is_list = isinstance(answer, (list, tuple))
        values = list(answer) if is_list else [answer]
        if parameters and isinstance(numbers := parameters[-1], Numbers):
            missing = len(values) - len(parameters)
            parameters = [*parameters, *[numbers] * missing]
        required = sum(not parameter.optional for parameter in parameters)
        if not required <= len(values) <= len(parameters):
            return answer
        values = [
            change(value, unit) if (unit := _find_unit(value, parameter)) else value
            for value, parameter in zip(values, parameters, strict=False)
        ]
        return values if is_list else values[0]


def _find_unit(value: Any, parameter: Parameter) -> str:
    """Return the unit of a value, or an empty text if it has none that can be converted."""
    if not isinstance(value, (int, float, Decimal)) or isinstance(value, bool):
        return ""
    if isinstance(parameter, Numbers):
        return parameter.unit
    if isinstance(parameter, Number) and not parameter.is_difference:
        return parameter.unit
    return ""


def add_unit_commands(instrument: "Instrument", units: Sequence[str]) -> dict[str, str]:
    """Add a command for the quantity of each unit. Return the units by the quantity."""
    defaults: dict[str, str] = {}
    for name in units:
        unit = normalize_unit(name)
        quantity = find_quantity(unit)
        if quantity is None:
            raise ValueError(f"{name} can't be converted into another unit")
        if quantity in defaults:
            raise ValueError(f"{name} and {defaults[quantity]} are for the same quantity")
        defaults[quantity] = unit
        _add_commands(instrument, quantity, unit)
    return defaults


def _add_commands(instrument: "Instrument", quantity: str, unit: str) -> None:
    if quantity == "TIME":
        names = _TIMES
    else:
        names = {name: name for name in find_related_units(unit)} | _ALIASES.get(quantity, {})
    words: dict[str, Word] = {}
    for name, target in names.items():
        # The first name is the one for the answers
        words.setdefault(target, Word(name))

    @instrument.command(f"UNIT:{quantity}", Choice(*names), ignores_lock=True)
    async def choose(context: "Context", name: Word) -> None:
        context.units.choose(quantity, names[name])

    @instrument.command(f"UNIT:{quantity}?")
    async def get_unit(context: "Context") -> Word:
        return words[context.units.find(unit)]
