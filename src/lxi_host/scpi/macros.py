"""Macros: names that clients give to a sequence of commands (IEEE 488.2, chapter 10.7)."""

import re
from collections.abc import Iterator
from typing import TYPE_CHECKING

from .errors import ScpiError
from .parameters import Block, Number, Text
from .parser import MAX_MNEMONIC_LENGTH, WHITE_SPACE, Unit, parse

if TYPE_CHECKING:
    from .instrument import Context, Instrument

_LABEL = re.compile(r"[A-Z]\w*(:[A-Z]\w*)*\??", re.ASCII)
_PLACEHOLDER = re.compile(r"\$([1-9])", re.ASCII)
_MAX_MACROS = 100
_MAX_LENGTH = 4096
# A macro can contain itself, so a short message could run forever
_MAX_CALLS = 100


class Macros:
    """The macros of one client."""

    def __init__(self) -> None:
        self.is_enabled = False
        self._bodies: dict[str, str] = {}
        """What to run for each label. A label is in upper case and has no colon at the start."""

    def expand(self, units: Iterator[Unit]) -> Iterator[Unit]:
        """Yield the commands. For the label of a macro, yield the commands in it instead.

        Each command can define or disable macros, so run it before the next one is requested.
        """
        calls = 0
        running = [units]
        while running:
            unit = next(running[-1], None)
            if unit is None:
                running.pop()
                continue
            label = unit.header.removeprefix(":")
            if not self.is_enabled or label not in self._bodies:
                yield unit
                continue
            calls += 1
            if calls > _MAX_CALLS:
                raise ScpiError(-276, label)
            running.append(_fill_in(self._bodies[label], unit.parameters))

    def define(self, label: str, body: str) -> None:
        label = _clean(label)
        words = label.removesuffix("?").split(":")
        if not _LABEL.fullmatch(label) or max(map(len, words)) > MAX_MNEMONIC_LENGTH:
            raise ScpiError(-273, label)
        if label in self._bodies:
            raise ScpiError(-277, label)
        if len(body) > _MAX_LENGTH:
            raise ScpiError(-275, f"it can have {_MAX_LENGTH} characters")
        if len(self._bodies) >= _MAX_MACROS:
            raise ScpiError(-270, f"there are already {_MAX_MACROS} macros")
        self._bodies[label] = body

    def remove(self, label: str) -> None:
        if self._bodies.pop(_clean(label), None) is None:
            raise ScpiError(-278, label)

    def remove_all(self) -> None:
        self._bodies.clear()

    def get_body(self, label: str) -> str:
        """Return the commands, or an empty text if there is no such macro."""
        return self._bodies.get(_clean(label), "")

    def get_labels(self) -> list[str]:
        return list(self._bodies)


def _clean(label: str) -> str:
    return label.lstrip(WHITE_SPACE).removeprefix(":").upper()


def _fill_in(body: str, values: list[str]) -> Iterator[Unit]:
    """Yield the commands of a macro, with the parameters of the client in place of $1 to $9."""
    units = list(parse(body))
    numbers = [
        int(number)
        for unit in units
        for parameter in unit.parameters
        if not _is_data(parameter)
        for number in _PLACEHOLDER.findall(parameter)
    ]
    count = max(numbers, default=0)
    if len(values) != count:
        raise ScpiError(-109 if len(values) < count else -108, f"the macro has {count} parameters")
    for unit in units:
        parameters = [
            parameter
            if _is_data(parameter)
            else _PLACEHOLDER.sub(lambda match: values[int(match[1]) - 1], parameter)
            for parameter in unit.parameters
        ]
        yield Unit(unit.header, parameters)


def _is_data(parameter: str) -> bool:
    """Whether the parameter is a string or a block, where $1 is only text."""
    return parameter.startswith(("'", '"', "#"))


class _Body:
    """The commands of a macro, as a block or a string."""

    optional = False

    @property
    def syntax(self) -> str:
        return "<block>"

    def parse(self, text: str) -> str:
        if text.startswith("#"):
            return Block().parse(text).decode("latin-1")
        return Text().parse(text)


def add_macro_commands(instrument: "Instrument") -> None:
    @instrument.command("*DMC", Text(), _Body())
    async def define(context: "Context", label: str, body: str) -> None:
        context.macros.define(label, body)

    @instrument.command("*RMC", Text())
    async def remove(context: "Context", label: str) -> None:
        context.macros.remove(label)

    @instrument.command("*PMC")
    async def remove_all(context: "Context") -> None:
        context.macros.remove_all()

    @instrument.command("*GMC?", Text())
    async def get_body(context: "Context", label: str) -> bytes:
        return context.macros.get_body(label).encode("latin-1", "replace")

    @instrument.command("*LMC?")
    async def get_labels(context: "Context") -> list[str]:
        return [f'"{label}"' for label in context.macros.get_labels()] or ['""']

    @instrument.command("*EMC", Number(minimum=-32767, maximum=32767))
    async def enable(context: "Context", value: float) -> None:
        context.macros.is_enabled = round(value) != 0

    @instrument.command("*EMC?")
    async def is_enabled(context: "Context") -> bool:
        return context.macros.is_enabled
