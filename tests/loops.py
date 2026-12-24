"""One event loop for the tests that only need it for a single call."""

import asyncio
import atexit
from collections.abc import Coroutine

_runner = asyncio.Runner()
atexit.register(_runner.close)


def run_shared[T](coroutine: Coroutine[object, object, T]) -> T:
    """Do the same as asyncio.run(), but always with the same event loop.

    On Windows, each new event loop opens a network connection to itself, and in rare cases the
    system refuses that (WinError 10055).
    """
    return _runner.run(coroutine)
