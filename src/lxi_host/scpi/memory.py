"""Saves and restores settings (IEEE 488.2, chapter 10, and SCPI-99, chapter 13)."""

from collections.abc import MutableMapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from .errors import ScpiError
from .formats import NumberFormat
from .parameters import ArbitraryText, Name, Number, format_value
from .parser import parse
from .units import Units

if TYPE_CHECKING:
    from .instrument import Context, Instrument

_MAX_NAMES = 100


@dataclass(frozen=True)
class _MemoryNumber:
    count: int
    optional: bool = False

    @property
    def syntax(self) -> str:
        return "<numeric_value>"

    def parse(self, text: str) -> int:
        number = round(Number().parse(text))
        if not 0 <= number < self.count:
            raise ScpiError(-222, text)
        return number


def add_memory_commands(
    instrument: "Instrument",
    headers: Sequence[str],
    count: int,
    memories: MutableMapping[int, str],
) -> None:
    headers = [f":{header.lstrip(':').upper()}" for header in headers]
    for header in headers:
        for text in header, f"{header}?":
            try:
                instrument.find(text)
            except ScpiError:
                raise ValueError(f"There is no command {text}") from None

    async def learn(context: "Context") -> str:
        """Return a message that restores the settings."""
        settings = []
        # The next client that uses the message can have chosen another format and other units
        units = context.units
        context = replace(context, format=NumberFormat(), units=Units())
        for header in headers:
            query, suffixes = instrument.find(f"{header}?")
            instrument.check_access(query, context.status)
            value = await query.handler(replace(context, suffixes=suffixes))
            value = units.find_part(header).add_suffixes(value, instrument.find_setting(header))
            settings.append(f"{header} {format_value(value)}")
        return ";".join(settings)

    @instrument.command("*LRN?")
    async def answer_settings(context: "Context") -> ArbitraryText:
        return ArbitraryText(await learn(context))

    @instrument.command("*SAV", _MemoryNumber(count))
    async def save(context: "Context", memory: int) -> None:
        memories[memory] = await learn(context)

    @instrument.command("*RCL", _MemoryNumber(count))
    async def recall(context: "Context", memory: int) -> None:
        if memory not in memories:
            raise ScpiError(-221, f"memory {memory} is empty")
        context = replace(context, format=NumberFormat(), units=Units())
        for unit in parse(memories[memory]):
            try:
                command, suffixes = instrument.find(unit.header)
                instrument.check_access(command, context.status)
                values = command.parse(unit.parameters, context.format, context.units)
                await command.handler(replace(context, suffixes=suffixes), *values)
            except ScpiError as error:
                # Like in a message, the other settings are still changed
                context.errors.push(error)

    @instrument.command("*SDS", _MemoryNumber(count))
    async def clear(context: "Context", memory: int) -> None:
        memories.pop(memory, None)

    @instrument.command("MEMory:NSTates?")
    async def get_count(context: "Context") -> int:
        return count

    _add_name_commands(instrument, count)


def _add_name_commands(instrument: "Instrument", count: int) -> None:
    """Let clients give names to the memories. They are only a help to remember the numbers."""
    names: dict[str, int] = {}

    @instrument.command("MEMory:STATe:CATalog?")
    async def catalog(context: "Context") -> list[str]:
        return [f'"{name}"' for name in names] or ['""']

    @instrument.command("MEMory:STATe:DEFine", Name(), _MemoryNumber(count))
    async def define(context: "Context", name: str, memory: int) -> None:
        if name not in names and len(names) >= _MAX_NAMES:
            raise ScpiError(-291, f"there are already {_MAX_NAMES} names")
        names[name] = memory

    @instrument.command("MEMory:STATe:DEFine?", Name())
    async def get_memory(context: "Context", name: str) -> int:
        if name not in names:
            raise ScpiError(-292, name)
        return names[name]
