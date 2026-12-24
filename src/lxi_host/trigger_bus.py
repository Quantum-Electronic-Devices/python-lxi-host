"""The eight trigger lines between LXI devices (LXI Wired Trigger Bus Extended Function 1.1)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .event_log import EventLog

_logger = logging.getLogger(__name__)

CHANNELS = 8


@dataclass(frozen=True)
class ChannelSettings:
    """What users can choose for each channel. Without an input or output, it is disabled."""

    is_input: bool = False
    is_output: bool = False
    is_wired_or: bool = False
    """True if several devices can use the channel at the same time. Otherwise it is driven."""
    has_bias: bool = False
    """True if this device pulls the channel low while nobody uses it. Each channel with Wired-OR
    needs exactly one such device."""

    @property
    def is_driven(self) -> bool:
        """How the driver has to work. The device with the bias always drives the channel."""
        return self.has_bias or not self.is_wired_or


class TriggerBusHardware(Protocol):
    """Controls the drivers of the bus. What it does depends on the device."""

    async def configure(self, channel: int, settings: ChannelSettings) -> None:
        """Use new settings for a channel from 0 to 7."""
        ...

    def drive(self, channel: int, is_on: bool) -> None:
        """Turn the output of a channel on or off. This must not take long."""
        ...


type ChannelHandler = Callable[[bool], Awaitable[None]]


class TriggerBus:
    """Connects the functions of a program to the channels LXI0 to LXI7.

    Python is slow in comparison with the bus. If a signal has to be exact to less than some
    milliseconds, the hardware has to connect it, and the program only controls that.
    """

    def __init__(self, hardware: TriggerBusHardware, *, log: EventLog | None = None) -> None:
        """The log gets all signals that go through the program."""
        self._hardware = hardware
        self._log = log
        self._settings = [ChannelSettings()] * CHANNELS
        self._handlers: dict[int, ChannelHandler] = {}
        self._tasks: set[asyncio.Future[Any]] = set()

    @property
    def settings(self) -> tuple[ChannelSettings, ...]:
        """The settings of all channels."""
        return tuple(self._settings)

    async def start(self) -> None:
        """Disable all channels, as LXI requires after the device is turned on."""
        for channel in range(CHANNELS):
            await self.configure(channel, ChannelSettings())

    async def configure(self, channel: int, settings: ChannelSettings) -> None:
        """Change a channel. LXI requires that users can do this."""
        _check(channel)
        await self._hardware.configure(channel, settings)
        self._settings[channel] = settings

    def on(self, channel: int, handler: ChannelHandler | None) -> None:
        """Call the coroutine function with True or False when the channel turns on or off."""
        _check(channel)
        if handler is None:
            self._handlers.pop(channel, None)
        else:
            self._handlers[channel] = handler

    def send(self, channel: int, is_on: bool) -> bool:
        """Turn a channel on or off. Return False if it is not an output."""
        _check(channel)
        if not self._settings[channel].is_output:
            return False
        self._hardware.drive(channel, is_on)
        self._write_log("Sent", channel, is_on)
        return True

    def receive(self, channel: int, is_on: bool) -> None:
        """The program calls this when the hardware notices a change. Not from another thread."""
        _check(channel)
        if not self._settings[channel].is_input:
            # Without a driver, noise can look like a signal
            return
        self._write_log("Received", channel, is_on)
        handler = self._handlers.get(channel)
        if handler is not None:
            task = asyncio.create_task(_respond(handler, channel, is_on))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def _write_log(self, action: str, channel: int, is_on: bool) -> None:
        if self._log is not None:
            self._log.add(f"{action} LXI{channel} {'on' if is_on else 'off'}")


async def _respond(handler: ChannelHandler, channel: int, is_on: bool) -> None:
    try:
        await handler(is_on)
    except Exception:
        _logger.exception("The response to the trigger channel LXI%s failed", channel)


def _check(channel: int) -> None:
    if not 0 <= channel < CHANNELS:
        raise ValueError("The trigger bus has the channels 0 to 7")
