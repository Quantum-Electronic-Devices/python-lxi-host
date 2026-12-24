"""The time that LXI devices share with IEEE 1588 (PTP)."""

import asyncio
from collections.abc import Callable

type Clock = Callable[[], int]
"""Returns the nanoseconds since the start of 1970 in TAI, the time scale of IEEE 1588."""

NANOSECONDS = 10**9

# The clock can be corrected while something waits for it
_MAX_SLEEP = 1.0


def format_time(time: int) -> str:
    """Return nanoseconds as seconds. A float is not exact enough for this."""
    seconds, nanoseconds = divmod(time, NANOSECONDS)
    return f"{seconds}.{nanoseconds:09}"


async def wait_until(clock: Clock, time: int) -> None:
    """Wait until the clock has reached a time. Returns at once if this is in the past."""
    while (remaining := time - clock()) > 0:  # noqa: ASYNC110
        await asyncio.sleep(min(remaining / NANOSECONDS, _MAX_SLEEP))
