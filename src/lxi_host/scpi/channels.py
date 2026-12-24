"""Lists of channels such as (@1,2:4) as a command parameter (SCPI-99, chapter 8.3.2)."""

import itertools
import math
import re

from .errors import ScpiError
from .instrument import Context, Instrument
from .parameters import Number
from .parser import MAX_MNEMONIC_LENGTH, WHITE_SPACE

_LIST = re.compile(r"\([\x00-\x20]*@([^()]*)\)")
_NAME = re.compile(r"[A-Z]\w*", re.ASCII | re.IGNORECASE)
# A short message can name the same range many times
_MAX_CHANNELS = 10_000
_MAX_PATHS = 100


class ChannelList:
    """The channels that a command is for, in the order that the client wants.

    The ranges are the channels that the instrument has: range(1, 5) for the channels 1 to 4. The
    value is a list of int. An instrument with several dimensions, such as a matrix switch, has a
    range for each of them. Then the client writes (@1!3) for row 1 and column 3, and the value is a
    list of tuples.

    Clients can also give names to lists, see add_path_commands(). There are no names of modules.
    """

    def __init__(self, *channels: range, optional: bool = False) -> None:
        if not channels:
            raise ValueError("The channels are missing")
        self.optional = optional
        self._channels = channels
        self._paths: dict[str, str] | None = None
        """The lists by the names that clients gave them. They don't contain names themselves."""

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
        paths = self._paths = {}
        name = _PathName()

        @instrument.command("ROUTe:PATH:CATalog?")
        async def catalog(context: Context) -> list[str]:
            return [f'"{path}"' for path in paths] or ['""']

        @instrument.command("ROUTe:PATH[:DEFine]", name, self)
        async def define(
            context: Context, path: str, channels: list[int] | list[tuple[int, ...]]
        ) -> None:
            if path not in paths and len(paths) >= _MAX_PATHS:
                raise ScpiError(-291, f"there are already {_MAX_PATHS} paths")
            paths[path] = ",".join(
                str(channel) if isinstance(channel, int) else "!".join(map(str, channel))
                for channel in channels
            )

        @instrument.command("ROUTe:PATH[:DEFine]?", name)
        async def read(context: Context, path: str) -> str:
            block = f"(@{self._find_path(path)})"
            return f"#{len(str(len(block)))}{len(block)}{block}"

        @instrument.command("ROUTe:PATH:DELete[:NAME]", name)
        async def delete(context: Context, path: str) -> None:
            self._find_path(path)
            del paths[path]

        @instrument.command("ROUTe:PATH:DELete:ALL")
        async def delete_all(context: Context) -> None:
            paths.clear()

    def _find_path(self, name: str) -> str:
        if self._paths is None or name not in self._paths:
            raise ScpiError(-292, name)
        return self._paths[name]

    def _expand(self, text: str) -> list[tuple[int, ...]]:
        """Return the channels of a list without its parentheses."""
        channels: list[tuple[int, ...]] = []
        # An empty list is allowed
        items = text.split(",") if text.strip(WHITE_SPACE) else []
        for item in items:
            name = item.strip(WHITE_SPACE)
            if _NAME.fullmatch(name):
                channels += self._expand(self._find_path(name.upper()))
                _check_size(len(channels))
            else:
                selected = self._select(item)
                _check_size(len(channels) + math.prod(map(len, selected)))
                # The last dimension changes first
                channels += itertools.product(*selected)
        return channels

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
        try:
            numbers = [round(Number().parse(number)) for number in texts]
        except ScpiError:
            raise ScpiError(-171, text) from None
        try:
            return [
                channels.index(number)
                for channels, number in zip(self._channels, numbers, strict=True)
            ]
        except ValueError:
            raise ScpiError(-222, f"there is no channel {text}") from None


class _PathName:
    """The name of a path. Upper and lower case are the same."""

    optional = False

    def parse(self, text: str) -> str:
        if not _NAME.fullmatch(text):
            raise ScpiError(-104, text)
        if len(text) > MAX_MNEMONIC_LENGTH:
            raise ScpiError(-144, text)
        return text.upper()


def _check_size(count: int) -> None:
    if count > _MAX_CHANNELS:
        raise ScpiError(-223, f"more than {_MAX_CHANNELS} channels")
