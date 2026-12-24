"""The locks with which a client keeps the others away from an instrument (IVI-6.1, chapter 6.5)."""

import asyncio
from collections.abc import Callable
from enum import IntEnum


class LockResult(IntEnum):
    """The control code of AsyncLockResponse."""

    FAILED = 0
    SUCCESS = 1
    """The lock was granted, or the exclusive lock was released."""
    SHARED_RELEASED = 2
    ERROR = 3


class Signal:
    """Wakes tasks that wait for something to become true."""

    def __init__(self) -> None:
        self._event = asyncio.Event()

    def notify(self) -> None:
        """Call this after every change that a task could wait for."""
        self._event.set()
        self._event = asyncio.Event()

    async def wait_for(self, condition: Callable[[], bool]) -> None:
        while not condition():
            await self._event.wait()


class InstrumentLock:
    """The locks of one instrument.

    One client can have the exclusive lock. Any number of clients that know the same key can have
    the shared lock, and one of them can have the exclusive lock at the same time.
    """

    def __init__(self) -> None:
        self.signal: Signal = Signal()
        self._exclusive: object | None = None
        self._shared: set[object] = set()
        self._key = b""

    @property
    def is_exclusive(self) -> bool:
        return self._exclusive is not None

    @property
    def holder_count(self) -> int:
        """The number of clients that have a lock. A client with both locks counts once."""
        return len(self._shared | {self._exclusive} - {None})

    def is_held_by(self, client: object) -> bool:
        return client is self._exclusive or client in self._shared

    def is_blocked(self, client: object) -> bool:
        """True if the client has to wait before it can use the instrument."""
        if self._exclusive is not None:
            return client is not self._exclusive
        return bool(self._shared) and client not in self._shared

    async def acquire(self, client: object, key: bytes, seconds: float) -> LockResult:
        """Wait for the shared lock with this key, or for the exclusive one if the key is empty."""
        if client is self._exclusive or (key and client in self._shared):
            return LockResult.ERROR
        try:
            async with asyncio.timeout(seconds):
                await self.signal.wait_for(lambda: self._is_available(client, key))
        except TimeoutError:
            return LockResult.FAILED
        if key:
            self._shared.add(client)
            self._key = key
        else:
            self._exclusive = client
        return LockResult.SUCCESS

    def _is_available(self, client: object, key: bytes) -> bool:
        if not key:
            return self._exclusive is None and (not self._shared or client in self._shared)
        if self._shared:
            return key == self._key
        return self._exclusive is None

    def release(self, client: object) -> LockResult:
        """Release the exclusive lock of the client or, if it has none, the shared one."""
        if client is self._exclusive:
            self._exclusive = None
            result = LockResult.SUCCESS
        elif client in self._shared:
            self._shared.remove(client)
            result = LockResult.SHARED_RELEASED
        else:
            return LockResult.ERROR
        self.signal.notify()
        return result
