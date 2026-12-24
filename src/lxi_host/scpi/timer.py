"""The timer of the instrument (SCPI-99, chapter 21.19.1)."""

import time
from typing import TYPE_CHECKING

from .parameters import Boolean, Number

if TYPE_CHECKING:
    from .instrument import Context, Instrument


class Timer:
    """Counts the seconds while it is running. All clients share it.

    They start, stop and set it with the commands SYSTem:TIME:TIMer, and *RST stops it at 0. The
    program can use its value for the time of a measurement.
    """

    def __init__(self, instrument: "Instrument") -> None:
        self._count = 0.0
        """The value when the timer was started, or when it was stopped."""
        self._start: float | None = None
        instrument.reset_functions.append(self._reset)
        self._add_commands(instrument)

    @property
    def is_running(self) -> bool:
        return self._start is not None

    @property
    def value(self) -> float:
        """The value in seconds."""
        if self._start is None:
            return self._count
        return self._count + time.monotonic() - self._start

    def set_value(self, value: float) -> None:
        """Set the value in seconds. A running timer continues from there."""
        self._count = value
        if self.is_running:
            self._start = time.monotonic()

    def start(self) -> None:
        if not self.is_running:
            self._start = time.monotonic()

    def stop(self) -> None:
        self._count = self.value
        self._start = None

    async def _reset(self) -> None:
        self.stop()
        self.set_value(0.0)

    def _add_commands(self, instrument: "Instrument") -> None:
        @instrument.command("SYSTem:TIME:TIMer:COUNt", Number("S", minimum=0, default=0))
        async def set_count(context: "Context", value: float) -> None:
            self.set_value(value)

        @instrument.command("SYSTem:TIME:TIMer:COUNt?")
        async def get_count(context: "Context") -> float:
            return round(self.value, 6)

        @instrument.command("SYSTem:TIME:TIMer[:STATe]", Boolean())
        async def set_state(context: "Context", is_running: bool) -> None:
            if is_running:
                self.start()
            else:
                self.stop()

        @instrument.command("SYSTem:TIME:TIMer[:STATe]?")
        async def get_state(context: "Context") -> bool:
            return self.is_running
