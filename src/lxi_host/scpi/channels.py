"""Lists of channels such as (@1,2:4) as a command parameter (SCPI-99, chapter 8.3.2)."""

import itertools
import math
import re

from .errors import ScpiError
from .parameters import Number
from .parser import WHITE_SPACE

_LIST = re.compile(r"\([\x00-\x20]*@([^()]*)\)")
# A short message can name the same range many times
_MAX_CHANNELS = 10_000


class ChannelList:
    """The channels that a command is for, in the order that the client wants.

    The ranges are the channels that the instrument has: range(1, 5) for the channels 1 to 4. The
    value is a list of int. An instrument with several dimensions, such as a matrix switch, has a
    range for each of them. Then the client writes (@1!3) for row 1 and column 3, and the value is a
    list of tuples.

    A client can only write numbers, not the names of modules or paths.
    """

    def __init__(self, *channels: range, optional: bool = False) -> None:
        if not channels:
            raise ValueError("The channels are missing")
        self.optional = optional
        self._channels = channels

    def parse(self, text: str) -> list[int] | list[tuple[int, ...]]:
        if not text.startswith("("):
            raise ScpiError(-104, text)
        match = _LIST.fullmatch(text)
        if not match:
            raise ScpiError(-171, text)
        channels: list[tuple[int, ...]] = []
        # An empty list is allowed
        items = match[1].split(",") if match[1].strip(WHITE_SPACE) else []
        for item in items:
            selected = self._select(item)
            if len(channels) + math.prod(map(len, selected)) > _MAX_CHANNELS:
                raise ScpiError(-223, f"more than {_MAX_CHANNELS} channels")
            # The last dimension changes first
            channels.extend(itertools.product(*selected))
        if len(self._channels) == 1:
            return [channel for (channel,) in channels]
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
