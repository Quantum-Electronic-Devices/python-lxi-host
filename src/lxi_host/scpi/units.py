"""The commands with which each client chooses its units (SCPI-99, chapter 25)."""

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, TypeIs

from .formats import Numbers
from .parameters import Choice, Number, Parameter, Word, format_value
from .quantities import (
    convert,
    find_quantity,
    find_related_quantities,
    find_related_units,
    normalize_unit,
)

if TYPE_CHECKING:
    from .instrument import Command, Context, Instrument

# Other names of the units. The ones for the time are the only ones that UNIT:TIME knows.
_ALIASES = {
    "POWer": {"WATT": "W", "DBMW": "DBM"},
    "VOLTage": {"VOLT": "V"},
    "TEMPerature": {"C": "CEL", "F": "FAR"},
}
_TIMES = {"HOUR": "HR", "MINute": "MIN", "SECond": "S"}
# More digits only show how inexact a float is
_DIGITS = 15


@dataclass(frozen=True)
class LocalUnit:
    """A command such as SOURce:VOLTage:UNIT, for a part of the instrument."""

    command: "Command"
    quantity: str
    unit: str
    """The unit that applies until the client chooses."""


class Units:
    """The units in which one client writes and reads numbers without a unit."""

    def __init__(
        self,
        defaults: Mapping[str, str] | None = None,
        local_units: Sequence[LocalUnit] = (),
        impedance: float | None = None,
    ) -> None:
        self.impedance = impedance
        """See Instrument.impedance."""
        self._defaults = {} if defaults is None else defaults
        """The units that apply until the client chooses, by the quantity."""
        self._local_units = local_units
        self._chosen: dict[str, str] = {}
        self._chosen_locally: dict[tuple[str, tuple[int, ...]], str] = {}
        """The units by the pattern of the command and its numeric suffixes."""
        self._overrides: dict[str, str] = {}
        """The units of a part of the instrument, by the quantity. They come first."""

    def reset(self) -> None:
        self._chosen.clear()
        self._chosen_locally.clear()

    def choose(self, quantity: str, unit: str) -> None:
        self._chosen[quantity] = unit

    def choose_locally(self, pattern: str, suffixes: tuple[int, ...], unit: str) -> None:
        self._chosen_locally[pattern, suffixes] = unit

    def find_part(self, header: str, impedance: float | None = None) -> "Units":
        """Return the units for the command with this header."""
        units = Units(self._defaults, self._local_units, impedance)
        units._chosen, units._chosen_locally = self._chosen, self._chosen_locally
        nodes = header.removesuffix("?").split(":")
        # The longest path comes last and replaces the others
        for end in range(2, len(nodes) + 1):
            path = ":".join(nodes[:end])
            for local_unit in self._local_units:
                suffixes = local_unit.command.match(f"{path}:UNIT")
                if suffixes is not None:
                    key = local_unit.command.pattern, suffixes
                    unit = self._chosen_locally.get(key, local_unit.unit)
                    units._overrides[local_unit.quantity] = unit
        return units

    def find(self, unit: str) -> str:
        """Return the unit that the client uses instead of this one."""
        unit = normalize_unit(unit)
        quantity = find_quantity(unit)
        if quantity is None:
            return unit
        return {**self._defaults, **self._chosen, **self._overrides}.get(quantity, unit)

    def convert(self, value: float | Decimal, unit: str) -> float | Decimal:
        """Convert a number for an answer from this unit into the one of the client."""
        unit = normalize_unit(unit)
        target = self.find(unit)
        if target == unit or not math.isfinite(value):
            return value
        return float(f"{convert(Decimal(str(value)), unit, target, self.impedance):.{_DIGITS}g}")

    def parse(self, parameters: Sequence[Parameter], texts: list[str]) -> list[object]:
        """Return the values of the parameters, in the units of the program."""
        return [
            parameter.parse(text, self.find(parameter.unit), self.impedance)
            if isinstance(parameter, Number) and not parameter.is_difference
            else parameter.parse(text)
            for parameter, text in zip(parameters, texts, strict=False)
        ]

    def convert_answer(self, answer: object, parameters: Sequence[Parameter]) -> object:
        """Convert the numbers in the answer to the query of a setting with these parameters."""
        return self._change(answer, parameters, self.convert)

    def add_suffixes(self, answer: object, parameters: Sequence[Parameter]) -> object:
        """Write the unit after the numbers of an answer that are in the units of the program.

        Then the client can send them back, whatever units it has chosen.
        """
        return self._change(answer, parameters, self._add_suffix)

    def _add_suffix(self, value: float | Decimal, unit: str) -> str | float | Decimal:
        quantity = find_quantity(normalize_unit(unit))
        can_change = quantity in self._defaults or quantity in self._overrides
        return f"{format_value(value)} {unit}" if can_change else value

    def _change(
        self,
        answer: object,
        parameters: Sequence[Parameter],
        change: Callable[[float | Decimal, str], object],
    ) -> object:
        """Return the answer with the result of the function for each number that has a unit."""
        values: list[object] = list(answer) if isinstance(answer, (list, tuple)) else [answer]
        if parameters and isinstance(numbers := parameters[-1], Numbers):
            missing = len(values) - len(parameters)
            parameters = [*parameters, *[numbers] * missing]
        required = sum(not parameter.optional for parameter in parameters)
        if not required <= len(values) <= len(parameters):
            return answer
        values = [
            change(value, unit) if _is_number(value) and (unit := _find_unit(parameter)) else value
            for value, parameter in zip(values, parameters, strict=False)
        ]
        return values if isinstance(answer, (list, tuple)) else values[0]


def _is_number(value: object) -> TypeIs[float | Decimal]:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def _find_unit(parameter: Parameter) -> str:
    """Return the unit of its values, or an empty text if it has none that can be converted."""
    if isinstance(parameter, Numbers):
        return parameter.unit
    if isinstance(parameter, Number) and not parameter.is_difference:
        return parameter.unit
    return ""


def _find_names(
    quantity: str, unit: str, impedance: float | None
) -> tuple[dict[str, str], dict[str, Word]]:
    """Return the unit for each name that clients can use, and the name for each unit."""
    if quantity == "TIME":
        names = _TIMES
    else:
        names = {name: name for name in find_related_units(unit, impedance)}
        for related_quantity in find_related_quantities(quantity, impedance):
            names |= _ALIASES.get(related_quantity, {})
    words: dict[str, Word] = {}
    for name, target in names.items():
        # The first name is the one for the answers
        words.setdefault(target, Word(name))
    return names, words


def _find_quantity(unit: str) -> str:
    quantity = find_quantity(unit)
    if quantity is None:
        raise ValueError(f"{unit} can't be converted into another unit")
    return quantity


def add_unit_commands(instrument: "Instrument", units: Sequence[str]) -> dict[str, str]:
    """Add a command for the quantity of each unit. Return the units by the quantity."""
    defaults: dict[str, str] = {}
    for name in units:
        unit = normalize_unit(name)
        quantity = _find_quantity(unit)
        if quantity in defaults:
            raise ValueError(f"{name} and {defaults[quantity]} are for the same quantity")
        defaults[quantity] = unit
        _add_commands(instrument, quantity, unit)
    return defaults


def _add_commands(instrument: "Instrument", quantity: str, unit: str) -> None:
    names, words = _find_names(quantity, unit, instrument.impedance)

    @instrument.command(f"UNIT:{quantity}", Choice(*names), ignores_lock=True)
    async def choose(context: "Context", name: Word) -> None:
        context.units.choose(quantity, names[name])

    @instrument.command(f"UNIT:{quantity}?")
    async def get_unit(context: "Context") -> Word:
        return words[context.units.find(unit)]


def add_local_unit_command(instrument: "Instrument", path: str, name: str) -> LocalUnit:
    unit = normalize_unit(name)
    quantity = _find_quantity(unit)
    names, words = _find_names(quantity, unit, instrument.impedance)
    pattern = f"{path}:UNIT"

    @instrument.command(pattern, Choice(*names), ignores_lock=True)
    async def choose(context: "Context", name: Word) -> None:
        context.units.choose_locally(pattern, context.suffixes, names[name])

    command = instrument.commands[-1]

    @instrument.command(f"{pattern}?")
    async def get_unit(context: "Context") -> Word:
        return words[context.units.find(unit)]

    return LocalUnit(command, quantity, unit)
