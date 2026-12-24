"""The commands that go on in the background (IEEE 488.2, chapter 12)."""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

from .errors import ScpiError

_MAX_OPERATIONS = 100


class PendingOperations:
    """The commands of one client that have started and not ended yet."""

    def __init__(self, on_completion: Callable[[], None]) -> None:
        """The function is called after *OPC, once there are no more operations."""
        self._on_completion = on_completion
        self._tasks: set[asyncio.Task[None]] = set()
        self._is_requested = False
        self._wake = asyncio.Event()

    def start(self, operation: Coroutine[Any, Any, None]) -> None:
        """Run it until it has to wait for something, and the rest in the background."""
        if len(self._tasks) >= _MAX_OPERATIONS:
            operation.close()
            raise ScpiError(-200, "too many operations are pending")
        task = asyncio.Task(operation, loop=asyncio.get_running_loop(), eager_start=True)
        if not task.done():
            self._tasks.add(task)
            task.add_done_callback(self._note_end)

    def _note_end(self, task: asyncio.Task[None]) -> None:
        self._tasks.remove(task)
        if self._tasks:
            return
        self._wake.set()
        if self._is_requested:
            self.request_completion()

    def request_completion(self) -> None:
        """Call the function when all operations have ended, which can be now (*OPC)."""
        self._is_requested = bool(self._tasks)
        if not self._is_requested:
            self._on_completion()

    def drop_request(self) -> None:
        """Forget the last *OPC."""
        self._is_requested = False

    async def wait(self) -> None:
        """Wait until all operations have ended, or until a device clear."""
        if self._tasks:
            self._wake.clear()
            await self._wake.wait()

    def device_clear(self) -> None:
        """Forget *OPC, *OPC? and *WAI. The operations themselves go on."""
        self.drop_request()
        self._wake.set()
