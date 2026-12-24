"""The commands for the clock of the instrument (SCPI-99, chapters 21.7, 21.19 and 21.20)."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone, tzinfo
from typing import TYPE_CHECKING

from .errors import ScpiError
from .parameters import Number

if TYPE_CHECKING:
    from .instrument import Context, Instrument


def add_clock_commands(
    instrument: "Instrument",
    get_time: Callable[[], datetime],
    set_time: Callable[[datetime], Awaitable[None]] | None,
) -> None:
    clock = _Clock(get_time)

    @instrument.command("SYSTem:DATE?")
    async def get_date(context: "Context") -> list[int]:
        now = clock.now
        return [now.year, now.month, now.day]

    @instrument.command("SYSTem:TIME?")
    async def get_time_of_day(context: "Context") -> str:
        now = clock.now
        return f"{now.hour},{now.minute},{now.second}.{now.microsecond:06}"

    @instrument.command("SYSTem:TZONe?")
    async def get_zone(context: "Context") -> list[int]:
        minutes = round((clock.now.utcoffset() or timedelta()) / timedelta(minutes=1))
        # Both have the same sign, because the client has to subtract both from the time
        hours = int(minutes / 60)
        return [hours, minutes - 60 * hours]

    @instrument.command("SYSTem:TZONe", Number("", -12, 12), Number("", -59, 59, optional=True))
    async def set_zone(context: "Context", hours: float, minutes: float = 0) -> None:
        clock.zone = timezone(timedelta(hours=round(hours), minutes=round(minutes)))

    if set_time is None:
        return

    @instrument.command("SYSTem:DATE", Number(), Number("", 1, 12), Number("", 1, 31))
    async def set_date(context: "Context", year: float, month: float, day: float) -> None:
        try:
            time = clock.now.replace(year=round(year), month=round(month), day=round(day))
        except (ValueError, OverflowError):
            raise ScpiError(-222, "there is no such day") from None
        await set_time(time)

    @instrument.command("SYSTem:TIME", Number("", 0, 23), Number("", 0, 59), Number("", 0, 60))
    async def set_time_of_day(
        context: "Context", hour: float, minute: float, second: float
    ) -> None:
        start = clock.now.replace(hour=round(hour), minute=round(minute), second=0, microsecond=0)
        # 60 seconds are allowed, and can lead to the next day
        await set_time(start + timedelta(seconds=second))


class _Clock:
    def __init__(self, get_time: Callable[[], datetime]) -> None:
        self._get_time = get_time
        self.zone: tzinfo | None = None
        """What the client has set. None is the time zone of the computer."""

    @property
    def now(self) -> datetime:
        return self._get_time().astimezone(self.zone)
