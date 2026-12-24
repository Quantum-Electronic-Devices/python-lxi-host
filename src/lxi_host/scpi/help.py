"""The SYSTem:HELP commands: which commands the instrument has (SCPI-99, chapter 21.9)."""

from typing import TYPE_CHECKING

from .errors import ScpiError
from .parameters import Text, quote

if TYPE_CHECKING:
    from .instrument import Command, Context, Instrument


def add_help_commands(instrument: "Instrument") -> None:
    @instrument.command("SYSTem:HELP:HEADers?")
    async def headers(context: "Context") -> bytes:
        lines = "".join(f"{line}\n" for line in _list_headers(instrument.commands))
        return lines.encode("ascii")

    @instrument.command("SYSTem:HELP:SYNTax?", Text())
    async def syntax(context: "Context", header: str) -> str:
        header = header.strip().upper()
        if not header.startswith((":", "*")):
            header = f":{header}"
        try:
            command, suffixes = instrument.find(header)
        except ScpiError:
            return quote("")
        # The suffix 1 can be left out
        numbers = ["[1]" if suffix == 1 else str(suffix) for suffix in suffixes]
        return quote(f"{command.format_header(numbers)} {command.syntax}".rstrip())


def _list_headers(commands: "list[Command]") -> list[str]:
    """Return the header of each command. A command and its query share one."""
    spellings = {spelling for command in commands for spelling in command.spellings}
    lines = []
    for command in commands:
        # *OPC? does not return what *OPC sets, so they are not a pair
        is_pair = command.pattern.removesuffix("?") != "*OPC" and any(
            spelling.removesuffix("?") + ("" if command.is_query else "?") in spellings
            for spelling in command.spellings
        )
        if is_pair and command.is_query:
            continue
        kind = "" if is_pair else "/qonly/" if command.is_query else "/nquery/"
        # The library doesn't know which suffixes the function for the command accepts
        lines.append(command.format_header(["{?:?}"] * command.suffix_count) + kind)
    return lines
