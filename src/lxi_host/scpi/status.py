"""The status registers of a client, and their commands (IEEE 488.2-1992, chapters 10 and 11)."""

import math
from enum import IntFlag
from typing import TYPE_CHECKING

from .errors import ErrorQueue, ScpiError
from .parameters import Number

if TYPE_CHECKING:
    from .instrument import Context, Instrument


class Event(IntFlag):
    """The bits of the Standard Event Status Register."""

    OPERATION_COMPLETE = 1
    REQUEST_CONTROL = 2
    QUERY_ERROR = 4
    DEVICE_ERROR = 8
    EXECUTION_ERROR = 16
    COMMAND_ERROR = 32
    USER_REQUEST = 64
    POWER_ON = 128


class StatusBit(IntFlag):
    """The bits of the status byte."""

    ERRORS = 4
    MESSAGE_AVAILABLE = 16
    EVENTS = 32
    MASTER_SUMMARY = 64


# SCPI-99, chapter 21.8: each hundred of the negative error numbers belongs to one event
_EVENT_OF_HUNDRED = {
    1: Event.COMMAND_ERROR,
    2: Event.EXECUTION_ERROR,
    3: Event.DEVICE_ERROR,
    4: Event.QUERY_ERROR,
    5: Event.POWER_ON,
    6: Event.USER_REQUEST,
    7: Event.REQUEST_CONTROL,
    8: Event.OPERATION_COMPLETE,
}


class Status:
    """The errors and events that a client has not read yet, and which of them it wants to see."""

    def __init__(self) -> None:
        self.errors = ErrorQueue(on_error=self._note_error)
        # A new client has not seen yet that the instrument was switched on
        self.events = Event.POWER_ON
        self.event_enable = 0
        self.service_request_enable = 0
        self.message_available = False
        """Set by a server that knows whether the client has read its last answer."""

    def _note_error(self, error: ScpiError) -> None:
        # The positive numbers belong to the instrument
        self.events |= _EVENT_OF_HUNDRED.get(-error.number // 100, Event.DEVICE_ERROR)

    @property
    def byte(self) -> int:
        """The answer to *STB?."""
        return self.get_byte(self.message_available)

    def get_byte(self, message_available: bool) -> int:
        """Return the status byte for a client that sees an unread answer, or none."""
        byte = 0
        if self.errors:
            byte |= StatusBit.ERRORS
        if message_available:
            byte |= StatusBit.MESSAGE_AVAILABLE
        if self.events & self.event_enable:
            byte |= StatusBit.EVENTS
        if byte & self.service_request_enable:
            byte |= StatusBit.MASTER_SUMMARY
        return int(byte)

    def read_events(self) -> int:
        """Return the Standard Event Status Register and clear it."""
        events, self.events = self.events, Event(0)
        return int(events)

    def clear(self) -> None:
        self.errors.clear()
        self.events = Event(0)


class _RegisterValue:
    """A number that is rounded to an integer from 0 to 255."""

    optional = False

    def parse(self, text: str) -> int:
        value = math.floor(Number().parse(text) + 0.5)
        if not 0 <= value <= 255:
            raise ScpiError(-222, text)
        return value


def add_status_commands(instrument: "Instrument") -> None:
    """Add the common commands that every instrument needs and that are the same for all."""

    @instrument.command("*CLS")
    async def clear(context: "Context") -> None:
        context.status.clear()

    @instrument.command("*ESE", _RegisterValue())
    async def set_event_enable(context: "Context", value: int) -> None:
        context.status.event_enable = value

    @instrument.command("*ESE?")
    async def event_enable(context: "Context") -> int:
        return context.status.event_enable

    @instrument.command("*ESR?")
    async def events(context: "Context") -> int:
        return context.status.read_events()

    @instrument.command("*SRE", _RegisterValue())
    async def set_service_request_enable(context: "Context", value: int) -> None:
        # The bit of the master summary itself can't be enabled
        context.status.service_request_enable = value & 0b1011_1111

    @instrument.command("*SRE?")
    async def service_request_enable(context: "Context") -> int:
        return context.status.service_request_enable

    @instrument.command("*STB?")
    async def status_byte(context: "Context") -> int:
        return context.status.byte

    # A client's commands run one after the other, so all earlier ones are complete by now

    @instrument.command("*OPC")
    async def note_completion(context: "Context") -> None:
        context.status.events |= Event.OPERATION_COMPLETE

    @instrument.command("*OPC?")
    async def is_complete(context: "Context") -> int:
        return 1

    @instrument.command("*WAI")
    async def wait(context: "Context") -> None:
        pass
