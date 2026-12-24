"""The steps of a setting that clients change with UP and DOWN (SCPI-99, chapter 7.2.1.3)."""

import math
from decimal import Decimal
from typing import TYPE_CHECKING

from .errors import ScpiError
from .parameters import Choice, Number, Word

if TYPE_CHECKING:
    from .instrument import Context, Instrument

_LINEAR = Word("LINear")
_LOGARITHMIC = Word("LOGarithmic")
# The steps within a decade
_SEQUENCES = {"L125": (1, 2, 5), "L13": (1, 3)}
# Makes sure that a value on a step counts as one, even if it is a bit off
_TOLERANCE = 1e-9


class Step:
    """How far UP and DOWN go. All clients share it, and can change it.

    The mode is LINear to add the increment, LOGarithmic for a number of steps per decade, or L125
    or L13 for the steps 1, 2, 5, 10 or 1, 3, 10.
    """

    def __init__(self, increment: float, *, per_decade: float = 1, mode: str = "LINear") -> None:
        self.increment = increment
        self.per_decade = per_decade
        self.mode: Word = STEP_MODES.parse(mode)

    def move(self, value: float, is_up: bool) -> Decimal:
        """Return the next value above or below this one."""
        if self.mode == _LINEAR:
            # Decimal gives exactly 0.3 for 0.1 + 0.2
            increment = Decimal(str(self.increment))
            return Decimal(str(value)) + (increment if is_up else -increment)
        if value <= 0:
            raise ScpiError(-221, f"{value} has no logarithmic steps")
        position = math.log10(value)
        if self.mode == _LOGARITHMIC:
            position *= self.per_decade
            if is_up:
                position = math.floor(position + _TOLERANCE) + 1
            else:
                position = math.ceil(position - _TOLERANCE) - 1
            return Decimal(str(10 ** (position / self.per_decade)))
        decade = math.floor(position)
        steps = [
            Decimal(f"{digit}E{exponent}")
            for exponent in range(decade - 1, decade + 3)
            for digit in _SEQUENCES[self.mode]
        ]
        if is_up:
            return min(step for step in steps if float(step) > value * (1 + _TOLERANCE))
        return max(step for step in steps if float(step) < value * (1 - _TOLERANCE))


STEP_MODES = Choice(_LINEAR, _LOGARITHMIC, *_SEQUENCES)


def add_step_commands(instrument: "Instrument", pattern: str, step: Step, unit: str) -> None:
    """Add the commands for the step of the setting with this pattern."""
    # A step of 3 dB is a change of 3 dBm
    unit = "DB" if unit.upper().startswith("DB") else unit

    @instrument.command(f"{pattern}:STEP[:INCRement]", Number(unit, 0, is_difference=True))
    async def set_increment(context: "Context", value: float) -> None:
        step.increment = value

    @instrument.command(f"{pattern}:STEP[:INCRement]?")
    async def get_increment(context: "Context") -> float:
        return step.increment

    @instrument.command(f"{pattern}:STEP:PDECade", Number(minimum=1, maximum=1000))
    async def set_steps_per_decade(context: "Context", value: float) -> None:
        step.per_decade = value

    @instrument.command(f"{pattern}:STEP:PDECade?")
    async def get_steps_per_decade(context: "Context") -> float:
        return step.per_decade

    @instrument.command(f"{pattern}:STEP:MODE", STEP_MODES)
    async def set_mode(context: "Context", mode: Word) -> None:
        step.mode = mode

    @instrument.command(f"{pattern}:STEP:MODE?")
    async def get_mode(context: "Context") -> Word:
        return step.mode
