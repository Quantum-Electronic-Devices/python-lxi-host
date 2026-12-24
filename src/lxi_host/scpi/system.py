"""The SYSTem commands that are the same for all instruments (SCPI-99, chapter 21)."""

from typing import TYPE_CHECKING

from .errors import MAX_NUMBER, MIN_NUMBER, NO_ERROR
from .expressions import NumericList

if TYPE_CHECKING:
    from .instrument import Context, Instrument

SCPI_VERSION = "1999.0"


def add_system_commands(instrument: "Instrument") -> None:
    @instrument.command("SYSTem:VERSion?")
    async def version(context: "Context") -> str:
        return SCPI_VERSION

    _add_error_commands(instrument)


def _add_error_commands(instrument: "Instrument") -> None:
    """Add the commands for the error queue (chapter 21.8)."""

    @instrument.command("SYSTem:ERRor[:NEXT]?")
    async def next_error(context: "Context") -> str:
        return context.errors.pop()

    @instrument.command("SYSTem:ERRor:ALL?")
    async def all_errors(context: "Context") -> str:
        return ",".join(map(str, context.errors.take(len(context.errors)))) or NO_ERROR

    @instrument.command("SYSTem:ERRor:CODE[:NEXT]?")
    async def next_code(context: "Context") -> int:
        return sum(error.number for error in context.errors.take(1))

    @instrument.command("SYSTem:ERRor:CODE:ALL?")
    async def all_codes(context: "Context") -> list[int]:
        return [error.number for error in context.errors.take(len(context.errors))] or [0]

    @instrument.command("SYSTem:ERRor:COUNt?")
    async def count(context: "Context") -> int:
        return len(context.errors)

    numbers = NumericList(MIN_NUMBER, MAX_NUMBER)

    @instrument.command("SYSTem:ERRor:ENABle[:LIST]", numbers)
    async def enable_only(context: "Context", ranges: list[tuple[float, float]]) -> None:
        context.errors.disable(MIN_NUMBER, MAX_NUMBER)
        await enable(context, ranges)

    @instrument.command("SYSTem:ERRor:ENABle[:LIST]?")
    async def enabled(context: "Context") -> str:
        ranges = context.errors.get_enabled()
        items = (str(first) if first == last else f"{first}:{last}" for first, last in ranges)
        return f"({','.join(items)})"

    @instrument.command("SYSTem:ERRor:ENABle:ADD", numbers)
    async def enable(context: "Context", ranges: list[tuple[float, float]]) -> None:
        for first, last in ranges:
            context.errors.enable(round(first), round(last))

    @instrument.command("SYSTem:ERRor:ENABle:DELete", numbers)
    async def disable(context: "Context", ranges: list[tuple[float, float]]) -> None:
        for first, last in ranges:
            context.errors.disable(round(first), round(last))
