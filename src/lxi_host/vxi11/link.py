"""The link of a client to an instrument, and what the client can do with it."""

import asyncio
from collections.abc import Callable
from enum import IntEnum, IntFlag

from ..hislip.lock import InstrumentLock
from ..scpi import ScpiError, Session


class ErrorCode(IntEnum):
    NOT_ACCESSIBLE = 3
    INVALID_LINK = 4
    INVALID_PARAMETER = 5
    NO_CHANNEL = 6
    NOT_SUPPORTED = 8
    OUT_OF_RESOURCES = 9
    LOCKED_BY_OTHER = 11
    NOT_LOCKED = 12
    TIMEOUT = 15
    ABORTED = 23
    CHANNEL_EXISTS = 29


class DeviceError(Exception):
    """A call that failed. The client gets the code."""

    def __init__(self, code: ErrorCode) -> None:
        super().__init__(code.name)
        self.code = code


class Flag(IntFlag):
    """The options of a call."""

    WAIT_FOR_LOCK = 1
    END = 8
    """The data is the end of a message."""
    TERMINATION_CHARACTER = 128
    """The client wants to read only up to a certain character."""


class Reason(IntFlag):
    """Why the server returns no more data."""

    REQUESTED_SIZE = 1
    TERMINATION_CHARACTER = 2
    END = 4


class Link:
    """Runs the messages of a client one after the other.

    A message runs in a task of its own. The client can ask for the status byte in the meantime, and
    waits for the end only when it reads the answer or sends the next message. All times are in
    milliseconds.
    """

    def __init__(
        self,
        session: Session,
        lock: InstrumentLock,
        tasks: asyncio.TaskGroup,
        max_message_length: int,
    ) -> None:
        self._session = session
        self._lock = lock
        # Everything a call can wait for uses the same signal
        self._signal = lock.signal
        self._tasks = tasks
        self._max_message_length = max_message_length
        self._program = bytearray()
        self._is_too_long = False
        self._is_running = False
        self._answer = b""
        self._clears = 0
        self._aborts = 0
        self._is_closed = False

    async def write(self, flags: int, io_timeout: int, lock_timeout: int, data: bytes) -> None:
        await self._prepare(flags, io_timeout, lock_timeout)
        self._program += data
        if len(self._program) > self._max_message_length:
            self._is_too_long = True
        if self._is_too_long:
            # Without one part, the others could mean something else
            self._program.clear()
        if flags & Flag.END:
            if self._is_too_long:
                self._session.errors.push(ScpiError(-363))
            text = self._program.decode("latin-1")
            self._drop_program()
            self._start(text)

    async def read(
        self, flags: int, io_timeout: int, lock_timeout: int, size: int, termination: int
    ) -> tuple[Reason, bytes]:
        await self._wait_for_access(flags, lock_timeout)
        try:
            await self._wait(lambda: bool(self._answer), io_timeout, ErrorCode.TIMEOUT)
        except DeviceError as error:
            if error.code is ErrorCode.TIMEOUT and not self._is_running:
                # The client has not asked anything
                self._session.errors.push(ScpiError(-420))
            raise
        data = self._answer[:size]
        reason = Reason(0)
        if flags & Flag.TERMINATION_CHARACTER:
            position = data.find(termination & 0xFF)
            if position >= 0:
                data = data[: position + 1]
                reason |= Reason.TERMINATION_CHARACTER
        if len(data) == size:
            reason |= Reason.REQUESTED_SIZE
        if len(data) == len(self._answer):
            reason |= Reason.END
            self._set_answer(b"")
        else:
            self._answer = self._answer[len(data) :]
        return reason, data

    async def read_status_byte(self, flags: int, lock_timeout: int) -> int:
        await self._wait_for_access(flags, lock_timeout)
        return self._session.status.poll(bool(self._answer))

    async def trigger(self, flags: int, io_timeout: int, lock_timeout: int) -> None:
        await self._prepare(flags, io_timeout, lock_timeout)
        self._start("*TRG")

    async def clear(self, flags: int, lock_timeout: int) -> None:
        """Drop everything but the command that is running."""
        await self._wait_for_access(flags, lock_timeout)
        self._clears += 1
        self._session.device_clear()
        self._drop_program()
        self._set_answer(b"")

    async def check_access(self, flags: int, lock_timeout: int) -> None:
        """For calls that have no effect, because there is no front panel."""
        await self._wait_for_access(flags, lock_timeout)

    async def lock(self, flags: int, lock_timeout: int) -> None:
        if self._lock.is_held_by(self):
            raise DeviceError(ErrorCode.LOCKED_BY_OTHER)
        await self._wait_for_access(flags, lock_timeout)
        await self._lock.acquire(self, b"", 0)

    def unlock(self) -> None:
        if not self._lock.is_held_by(self):
            raise DeviceError(ErrorCode.NOT_LOCKED)
        self._lock.release(self)

    def enable_service_requests(self, notify: Callable[[], None] | None) -> None:
        """Set what to call when the client should ask for the status byte. None turns it off."""
        self._session.status.on_service_request = notify

    def abort(self) -> None:
        """End the call that is waiting for something. The command that is running continues."""
        self._aborts += 1
        self._signal.notify()

    def note_disconnection(self) -> None:
        """Stop to wait for things that only matter to a client that is still there."""
        self._is_closed = True
        self._signal.notify()

    async def finish(self) -> None:
        """Wait until the message that is running has ended."""
        await self._signal.wait_for(lambda: not self._is_running)

    def release(self) -> None:
        """Release what belongs to the link."""
        self.enable_service_requests(None)
        if self._lock.is_held_by(self):
            self._lock.release(self)

    async def _prepare(self, flags: int, io_timeout: int, lock_timeout: int) -> None:
        """Wait until the next message can run, and drop the answer to the last one."""
        await self._wait_until_idle(io_timeout)
        await self._wait_for_access(flags, lock_timeout)
        if self._answer:
            self._session.errors.push(ScpiError(-410))
            self._set_answer(b"")

    def _drop_program(self) -> None:
        self._program.clear()
        self._is_too_long = False

    def _set_answer(self, answer: bytes) -> None:
        self._answer = answer
        self._session.status.message_available = bool(answer)

    def _start(self, text: str) -> None:
        self._is_running = True
        self._tasks.create_task(self._run(text))

    async def _run(self, text: str) -> None:
        clears = self._clears
        answer = None
        try:
            for line in text.split("\n"):
                if not line.strip():
                    continue
                if answer is not None:
                    self._session.errors.push(ScpiError(-410))
                answer = await self._session.execute(line)
                if self._clears != clears:
                    return
            if answer is not None:
                self._set_answer(answer.encode("ascii", "replace") + b"\n")
        finally:
            self._is_running = False
            self._signal.notify()

    async def _wait_until_idle(self, io_timeout: int) -> None:
        # Also without the client, so that the last thing it has sent is still carried out
        await self._wait(
            lambda: not self._is_running, io_timeout, ErrorCode.TIMEOUT, needs_client=False
        )

    async def _wait_for_access(self, flags: int, lock_timeout: int) -> None:
        """Wait while another client has locked the instrument, if this one wants to wait."""
        await self._wait(
            lambda: not self._lock.is_blocked(self),
            lock_timeout if flags & Flag.WAIT_FOR_LOCK else 0,
            ErrorCode.LOCKED_BY_OTHER,
        )

    async def _wait(
        self,
        condition: Callable[[], bool],
        milliseconds: int,
        error: ErrorCode,
        *,
        needs_client: bool = True,
    ) -> None:
        aborts = self._aborts

        def is_over() -> bool:
            return condition() or self._aborts != aborts or (needs_client and self._is_closed)

        try:
            async with asyncio.timeout(milliseconds / 1000):
                await self._signal.wait_for(is_over)
        except TimeoutError:
            raise DeviceError(error) from None
        if not condition():
            raise DeviceError(ErrorCode.ABORTED)
