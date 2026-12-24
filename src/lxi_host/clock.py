"""The time that LXI devices share with IEEE 1588 (PTP)."""

import asyncio
from collections.abc import Callable

type Clock = Callable[[], int]
"""Returns the nanoseconds since the start of 1970 in TAI, the time scale of IEEE 1588."""

NANOSECONDS = 10**9

# The clock can be corrected while something waits for it
_MAX_SLEEP = 1.0


async def wait_until(clock: Clock, time: int) -> None:
    """Wait until the clock has reached a time. Returns at once if this is in the past."""
    while (remaining := time - clock()) > 0:  # noqa: ASYNC110
        await asyncio.sleep(min(remaining / NANOSECONDS, _MAX_SLEEP))
