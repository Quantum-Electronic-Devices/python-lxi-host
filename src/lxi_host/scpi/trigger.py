"""The trigger model: when an instrument measures or does something else (SCPI-99, chapter 24)."""

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Sequence

from .errors import ErrorQueue, ScpiError
from .instrument import Context, Instrument
from .parameters import Boolean, Choice, Number, Word
from .status import Operation

_IMMEDIATE = Word("IMMediate")
_BUS = Word("BUS")
_TIMER = Word("TIMer")
_HOLD = Word("HOLD")
_MIN_PERIOD = 1e-3
_MAX_SECONDS = 1e6
_MAX_COUNT = 1e9

_logger = logging.getLogger(__name__)


class TriggerModel:
    """Calls a function each time that the instrument is triggered.

    Clients start it with INITiate, stop it with ABORt, and choose with TRIGger:SOURce what it waits
    for: nothing (IMMediate), *TRG or the trigger of the protocol (BUS), a TIMer, TRIGger:IMMediate
    (HOLD), or one of the other sources. TRIGger:COUNt says how often the function is called, and
    TRIGger:DELay how long to wait before. ARM has the same commands and is a layer around it, so
    the whole number of calls is ARM:COUNt times TRIGger:COUNt.

    All clients share the model, and *RST resets it.
    """

    def __init__(
        self,
        instrument: Instrument,
        action: Callable[[], Awaitable[None]],
        sources: Sequence[str] = (),
    ) -> None:
        """The other sources are words such as EXTernal. Call notify() when one of them triggers.

        ABORt and *RST cancel the function if it is running.
        """
        self._action = action
        self._instrument = instrument
        self._arm = _Layer(instrument, "ARM", Operation.WAITING_FOR_ARM, sources)
        self._trigger = _Layer(instrument, "TRIGger", Operation.WAITING_FOR_TRIGGER, sources)
        self._is_continuous = False
        self._task: asyncio.Task[None] | None = None
        self._add_commands()
        instrument.reset_functions.append(self._reset)

    def notify(self, source: str) -> bool:
        """Tell that a source has triggered. Return False if the instrument does not wait for it.

        Use it only in the event loop of the server.
        """
        return self._arm.notify(source) or self._trigger.notify(source)

    def _add_commands(self) -> None:
        # In the background, so that the client can send *TRG or ABORt in the meantime
        @self._instrument.command("INITiate[:IMMediate][:ALL]", background=True)
        async def initiate(context: Context) -> None:
            if self._is_running or self._is_continuous:
                raise ScpiError(-213)
            await asyncio.wait([self._start(context.errors)])

        @self._instrument.command("INITiate:CONTinuous[:ALL]", Boolean())
        async def set_continuous(context: Context, value: bool) -> None:
            self._is_continuous = value
            if value and not self._is_running:
                self._start(context.errors)

        @self._instrument.command("INITiate:CONTinuous[:ALL]?")
        async def is_continuous(context: Context) -> bool:
            return self._is_continuous

        @self._instrument.command("ABORt", ignores_lock=True)
        async def abort(context: Context) -> None:
            await self._stop()
            if self._is_continuous and not self._is_running:
                self._start(context.errors)

        @self._instrument.command("*TRG")
        async def trigger(context: Context) -> None:
            if not self.notify(_BUS):
                raise ScpiError(-211)

    @property
    def _is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def _start(self, errors: ErrorQueue) -> asyncio.Task[None]:
        """Start the model for the client who gets the errors.

        It has reached the point where it waits for a trigger when this function returns, so a *TRG
        in the same message is not lost.
        """
        loop = asyncio.get_running_loop()
        self._task = asyncio.Task(self._run(errors), loop=loop, eager_start=True)
        return self._task

    async def _stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.wait([self._task])

    async def _reset(self) -> None:
        self._is_continuous = False
        await self._stop()
        self._arm.reset()
        self._trigger.reset()

    async def _run(self, errors: ErrorQueue) -> None:
        try:
            while True:
                await self._run_cycle()
                if not self._is_continuous:
                    return
        except ScpiError as error:
            errors.push(error)
        except Exception:
            _logger.exception("The function for the trigger failed")
            errors.push(ScpiError(-300))
        # It would only fail again and again
        self._is_continuous = False

    async def _run_cycle(self) -> None:
        self._arm.start()
        while await self._arm.wait():
            self._trigger.start()
            while await self._trigger.wait():
                await self._action()
                # Without it, a function that never waits would stop everything else
                await asyncio.sleep(0)


class _Layer:
    """One of the steps in which the model waits for something: ARM or TRIGger."""

    def __init__(
        self, instrument: Instrument, node: str, condition: Operation, sources: Sequence[str]
    ) -> None:
        self._instrument = instrument
        self._condition = condition
        self._passes = 0
        self._last_tick = -math.inf
        self._waiter: asyncio.Future[bool] | None = None
        """Set while the layer waits. The result ends it, and is True for IMMediate."""
        self._detects_events = False
        self.reset()
        self._add_commands(f"{node}[:SEQuence]", sources)

    def reset(self) -> None:
        self.source = _IMMEDIATE
        self.count = 1
        self.delay = 0.0
        self.period = 1.0

    def start(self) -> None:
        self._passes = 0
        self._last_tick = -math.inf

    def notify(self, source: str) -> bool:
        if not self._detects_events or source != self.source:
            return False
        return self._end_sleep(is_immediate=False)

    async def wait(self) -> bool:
        """Wait for the next event and the delay after it. Return False after the last pass."""
        if self._passes >= self.count:
            return False
        self._passes += 1
        is_skipped = False
        if self.source != _IMMEDIATE:
            self._detects_events = True
            try:
                is_skipped = await self._sleep(self._get_wait_time())
            finally:
                self._detects_events = False
        if self.delay and not is_skipped:
            await self._sleep(self.delay)
        return True

    def _get_wait_time(self) -> float | None:
        if self.source != _TIMER:
            return None
        # If the function takes longer than the period, the next tick is now
        now = asyncio.get_running_loop().time()
        self._last_tick = max(now, self._last_tick + self.period)
        return self._last_tick - now

    async def _sleep(self, seconds: float | None) -> bool:
        """Wait for the time, an event or IMMediate. Return True if it was IMMediate."""
        waiter: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._waiter = waiter
        self._instrument.operation.set(self._condition)
        try:
            async with asyncio.timeout(seconds):
                return await waiter
        except TimeoutError:
            return False
        finally:
            self._waiter = None
            self._instrument.operation.set(self._condition, False)

    def _end_sleep(self, is_immediate: bool) -> bool:
        """Return False if the layer does not wait, or only until its task runs again."""
        if self._waiter is None or self._waiter.done():
            return False
        self._waiter.set_result(is_immediate)
        return True

    def _add_commands(self, node: str, sources: Sequence[str]) -> None:
        choice = Choice(_IMMEDIATE, _BUS, _TIMER, _HOLD, *sources)

        @self._instrument.command(f"{node}[:IMMediate]")
        async def go_on(context: Context) -> None:
            if not self._end_sleep(is_immediate=True):
                raise ScpiError(-211)

        @self._instrument.command(f"{node}:SOURce", choice)
        async def set_source(context: Context, source: Word) -> None:
            self.source = source

        @self._instrument.command(f"{node}:SOURce?")
        async def get_source(context: Context) -> Word:
            return self.source

        @self._instrument.command(f"{node}:COUNt", Number("", 1, _MAX_COUNT, 1))
        async def set_count(context: Context, count: float) -> None:
            self.count = round(count)

        @self._instrument.command(f"{node}:COUNt?")
        async def get_count(context: Context) -> int:
            return self.count

        @self._instrument.command(f"{node}:DELay", Number("S", 0, _MAX_SECONDS, 0))
        async def set_delay(context: Context, delay: float) -> None:
            self.delay = delay

        @self._instrument.command(f"{node}:DELay?")
        async def get_delay(context: Context) -> float:
            return self.delay

        @self._instrument.command(f"{node}:TIMer", Number("S", _MIN_PERIOD, _MAX_SECONDS, 1))
        async def set_period(context: Context, period: float) -> None:
            self.period = period

        @self._instrument.command(f"{node}:TIMer?")
        async def get_period(context: Context) -> float:
            return self.period
