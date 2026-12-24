"""Measured data with its time (LXI Timestamped Data Extended Function 1.0, chapter 3.6)."""

from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass

from .clock import Clock


@dataclass(frozen=True)
class Timestamped[T]:
    """A value with the time when it was measured.

    A SCPI command can return it. Clients then get the value, a comma and the time in seconds.
    """

    value: T
    time: int = 0
    """Nanoseconds since the start of 1970 in TAI, or 0 if the device doesn't have IEEE 1588."""


@dataclass(frozen=True)
class TimeSeries[T]:
    """Values that were measured at regular intervals.

    A SCPI command can return it. Clients then get the time of the first value, the interval, and
    the values, with commas between them. Both times are in seconds.
    """

    values: Sequence[T]
    interval: int
    """Nanoseconds between two values."""
    time: int = 0
    """The time of the first value, as in Timestamped."""

    def __iter__(self) -> Iterator[Timestamped[T]]:
        """Return each value with its own time."""
        for number, value in enumerate(self.values):
            yield Timestamped(value, self.time and self.time + number * self.interval)


async def measure[T](function: Callable[[], Awaitable[T]], clock: Clock | None) -> Timestamped[T]:
    """Call a coroutine function that measures something, and add the time when it has started.

    If the hardware knows the time, create a Timestamped with it instead, because that is exact.
    """
    time = 0 if clock is None else clock()
    return Timestamped(await function(), time)
