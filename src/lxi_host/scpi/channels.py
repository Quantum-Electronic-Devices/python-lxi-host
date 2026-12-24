"""Lists of channels such as (@1,2:4) as a command parameter (SCPI-99, chapter 8.3.2)."""

import itertools
import math
import re
from collections.abc import Container, Mapping

from .errors import ScpiError
from .instrument import Context, Instrument
from .parameters import Number
from .parser import MAX_MNEMONIC_LENGTH, WHITE_SPACE, split

_LIST = re.compile(r"\([\x00-\x20]*@((?:[^()]|\([^()]*\))*)\)")
_MODULE = re.compile(r"([^()]*)\(([^()]*)\)")
_NAME = re.compile(r"[A-Z]\w*", re.ASCII | re.IGNORECASE)
# A short message can name the same range many times
_MAX_CHANNELS = 10_000
_MAX_NAMES = 100


class ChannelList:
    """The channels that a command is for, in the order that the client wants.

    The ranges are the channels that the instrument has: range(1, 5) for the channels 1 to 4. The
    value is a list of int. An instrument with several dimensions, such as a matrix switch, has a
    range for each of them. Then the client writes (@1!3) for row 1 and column 3, and the value is a
    list of tuples.

    An instrument with modules, such as cards for a switch box, has a ChannelList for each of them,
    by its number. Then the client writes (@2(1:3)) for the channels 1 to 3 of module 2, and the
    value is a list of tuples, which start with the module: (2, 1), (2, 2), (2, 3).

    Clients can also give names to lists and modules, see add_path_commands() and
    add_module_commands().
    """

    def __init__(
        self,
        *channels: range,
        modules: "Mapping[int, ChannelList] | None" = None,
        optional: bool = False,
    ) -> None:
        if bool(channels) == bool(modules):
            raise ValueError("Either the channels or the modules are required")
        self.optional = optional
        self._channels = channels
        self._modules = modules or {}
        self._paths: dict[str, str] = {}
        """The lists by the names that clients gave them. They don't contain names themselves."""
        self._module_names: dict[str, int] = {}

    @property
    def syntax(self) -> str:
        return "<channel_list>"

    def parse(self, text: str) -> list[int] | list[tuple[int, ...]]:
        if not text.startswith("("):
            raise ScpiError(-104, text)
        match = _LIST.fullmatch(text)
        if not match:
            raise ScpiError(-171, text)
        channels = self._expand(match[1])
        if len(self._channels) == 1:
            return [channel for (channel,) in channels]
        return channels

    def add_path_commands(self, instrument: Instrument) -> None:
        """Add the ROUTe:PATH commands, with which clients give names to lists of channels.

        The names are the same for all clients, and work in all commands with this parameter: after
        ROUTe:PATH:DEFine INPUTS,(@1:4), the list (@INPUTS,7) has the channels 1 to 4 and 7. They
        are lost when the program ends.
        """
        _add_name_commands(instrument, "ROUTe:PATH", self._paths)

        @instrument.command("ROUTe:PATH[:DEFine]", _Name(), self)
        async def define(
            context: Context, path: str, channels: list[int] | list[tuple[int, ...]]
        ) -> None:
            _add_name(self._paths, path, ",".join(map(self._format, channels)), self._module_names)

        @instrument.command("ROUTe:PATH[:DEFine]?", _Name())
        async def read(context: Context, path: str) -> bytes:
            return f"(@{_find(self._paths, path)})".encode()

    def add_module_commands(self, instrument: Instrument) -> None:
        """Add the ROUTe:MODule commands, with which clients give names to modules.

        After ROUTe:MODule:DEFine RELAYS,2, the list (@RELAYS(1:3)) is the same as (@2(1:3)). The
        names are the same for all clients, and are lost when the program ends.
        """
        _add_name_commands(instrument, "ROUTe:MODule", self._module_names)

        @instrument.command("ROUTe:MODule[:DEFine]", _Name(), Number())
        async def define(context: Context, name: str, module: float) -> None:
            if round(module) not in self._modules:
                raise ScpiError(-222, f"there is no module {round(module)}")
            _add_name(self._module_names, name, round(module), self._paths)

        @instrument.command("ROUTe:MODule[:DEFine]?", _Name())
        async def read(context: Context, name: str) -> int:
            return _find(self._module_names, name)

    def _format(self, channel: int | tuple[int, ...]) -> str:
        """Return a channel as clients write it."""
        if isinstance(channel, int):
            return str(channel)
        if self._modules:
            module, *numbers = channel
            return f"{module}({'!'.join(map(str, numbers))})"
        return "!".join(map(str, channel))

    def _expand(self, text: str) -> list[tuple[int, ...]]:
        """Return the channels of a list without its parentheses."""
        channels: list[tuple[int, ...]] = []
        # An empty list is allowed
        items = split(text, ",") if text.strip(WHITE_SPACE) else []
        for item in items:
            name = item.strip(WHITE_SPACE)
            if _NAME.fullmatch(name):
                channels += self._expand(_find(self._paths, name.upper()))
                _check_size(len(channels))
            elif module := _MODULE.fullmatch(name):
                channels += self._expand_module(*module.groups())
                _check_size(len(channels))
            else:
                selected = self._select(item)
                _check_size(len(channels) + math.prod(map(len, selected)))
                # The last dimension changes first
                channels += itertools.product(*selected)
        return channels

    def _expand_module(self, name: str, text: str) -> list[tuple[int, ...]]:
        """Return the channels of a module, with its number in front."""
        name = name.strip(WHITE_SPACE)
        if not self._modules or not name or not text.strip(WHITE_SPACE):
            raise ScpiError(-171, f"{name}({text})")
        if _NAME.fullmatch(name):
            number = _find(self._module_names, name.upper())
        else:
            number = _read_number(name)
            if number not in self._modules:
                raise ScpiError(-222, f"there is no module {name}")
        return [(number, *channel) for channel in self._modules[number]._expand(text)]

    def _select(self, item: str) -> list[range]:
        """Return the channels of a range such as 1!1:2!3, or of a single one, by dimension."""
        first, colon, last = item.partition(":")
        start = self._read(first)
        stop = self._read(last) if colon else start
        return [
            # A range can also go down
            channels[a : b + 1] if a <= b else channels[b : a + 1][::-1]
            for channels, a, b in zip(self._channels, start, stop, strict=True)
        ]

    def _read(self, text: str) -> list[int]:
        """Return the position of a channel such as 1!3 in each of the ranges."""
        texts = [number.strip(WHITE_SPACE) for number in text.split("!")]
        if len(texts) != len(self._channels) or not all(texts):
            raise ScpiError(-171, text)
        numbers = map(_read_number, texts)
        try:
            return [
                channels.index(number)
                for channels, number in zip(self._channels, numbers, strict=True)
            ]
        except ValueError:
            raise ScpiError(-222, f"there is no channel {text}") from None


class _Name:
    """The name of a path or module. Upper and lower case are the same."""

    optional = False

    @property
    def syntax(self) -> str:
        return "<name>"

    def parse(self, text: str) -> str:
        if not _NAME.fullmatch(text):
            raise ScpiError(-104, text)
        if len(text) > MAX_MNEMONIC_LENGTH:
            raise ScpiError(-144, text)
        return text.upper()


def _add_name_commands[T](instrument: Instrument, node: str, names: dict[str, T]) -> None:
    @instrument.command(f"{node}:CATalog?")
    async def catalog(context: Context) -> list[str]:
        return [f'"{name}"' for name in names] or ['""']

    @instrument.command(f"{node}:DELete[:NAME]", _Name())
    async def delete(context: Context, name: str) -> None:
        _find(names, name)
        del names[name]

    @instrument.command(f"{node}:DELete:ALL")
    async def delete_all(context: Context) -> None:
        names.clear()


def _add_name[T](names: dict[str, T], name: str, value: T, others: Container[str]) -> None:
    if name in others:
        # A name can only stand for one thing (SCPI-99, chapter 11)
        raise ScpiError(-293, name)
    if name not in names and len(names) >= _MAX_NAMES:
        raise ScpiError(-291, f"there are already {_MAX_NAMES} names")
    names[name] = value


def _find[T](names: dict[str, T], name: str) -> T:
    if name not in names:
        raise ScpiError(-292, name)
    return names[name]


def _read_number(text: str) -> int:
    try:
        return round(Number().parse(text))
    except ScpiError:
        raise ScpiError(-171, text) from None


def _check_size(count: int) -> None:
    if count > _MAX_CHANNELS:
        raise ScpiError(-223, f"more than {_MAX_CHANNELS} channels")
