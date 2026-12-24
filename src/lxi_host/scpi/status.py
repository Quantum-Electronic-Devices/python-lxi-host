"""The status registers and their commands.

See chapters 10 and 11 of IEEE 488.2-1992, and in SCPI-99 chapter 9 of the first and chapter 20 of
the second volume.
"""

import math
import weakref
from collections.abc import Callable, Sequence
from enum import IntFlag
from typing import TYPE_CHECKING, NamedTuple

from .errors import MAX_NUMBER, MIN_NUMBER, ErrorQueue, ScpiError
from .operations import PendingOperations
from .parameters import Choice, Number, Word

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


class Operation(IntFlag):
    """The bits of the operation status. 8 to 12 are free for the instrument."""

    CALIBRATING = 1 << 0
    SETTLING = 1 << 1
    RANGING = 1 << 2
    SWEEPING = 1 << 3
    MEASURING = 1 << 4
    WAITING_FOR_TRIGGER = 1 << 5
    WAITING_FOR_ARM = 1 << 6
    CORRECTING = 1 << 7
    INSTRUMENT_SUMMARY = 1 << 13
    PROGRAM_RUNNING = 1 << 14


class Questionable(IntFlag):
    """The bits of the questionable status. 9 to 12 are free for the instrument."""

    VOLTAGE = 1 << 0
    CURRENT = 1 << 1
    TIME = 1 << 2
    POWER = 1 << 3
    TEMPERATURE = 1 << 4
    FREQUENCY = 1 << 5
    PHASE = 1 << 6
    MODULATION = 1 << 7
    CALIBRATION = 1 << 8
    INSTRUMENT_SUMMARY = 1 << 13
    COMMAND_WARNING = 1 << 14


class StatusBit(IntFlag):
    """The bits of the status byte."""

    ERRORS = 4
    QUESTIONABLE = 8
    MESSAGE_AVAILABLE = 16
    EVENTS = 32
    MASTER_SUMMARY = 64
    OPERATION = 128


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


# The registers that can explain a bit in detail
_REGISTER_NAMES: dict[Questionable, str] = {
    Questionable.VOLTAGE: "VOLTage",
    Questionable.CURRENT: "CURRent",
    Questionable.TIME: "TIMe",
    Questionable.POWER: "POWer",
    Questionable.TEMPERATURE: "TEMPerature",
    Questionable.FREQUENCY: "FREQuency",
    Questionable.PHASE: "PHASe",
    Questionable.MODULATION: "MODulation",
    Questionable.CALIBRATION: "CALibration",
}

# Bit 15 is always 0
_ALL_CONDITIONS = 0x7FFF
_MAX_INSTRUMENT_NUMBER = 14
_DEFAULT_FORMAT = Word("ASCii")
_REGISTER_FORMATS = {"ASCii": "{}", "BINary": "#B{:b}", "HEXadecimal": "#H{:X}", "OCTal": "#Q{:o}"}


class Conditions:
    """What is the case in an instrument right now, one bit for each condition.

    The program sets it, and all clients see it. Use it only in the event loop of the server.
    """

    def __init__(self) -> None:
        self._value = 0
        self._registers: weakref.WeakSet[ConditionEvents] = weakref.WeakSet()

    @property
    def value(self) -> int:
        return self._value

    @value.setter
    def value(self, value: int) -> None:
        if not 0 <= value <= _ALL_CONDITIONS:
            raise ValueError(f"{value} does not fit into 15 bits")
        self._value = int(value)
        for register in self._registers:
            register.note_change()

    def set(self, bits: int, active: bool = True) -> None:
        """Set or clear some bits, and leave the others as they are."""
        self.value = self._value | bits if active else self._value & ~int(bits)

    def add_register(self, register: "ConditionEvents") -> None:
        self._registers.add(register)


class ConditionEvents:
    """The conditions that have changed since a client last asked.

    With a parent, it explains one bit of the parent, which is set while there are enabled events.
    """

    def __init__(
        self,
        conditions: Conditions,
        on_change: Callable[[], None],
        parent: "ConditionEvents | None" = None,
        parent_bit: int = 0,
    ) -> None:
        self._conditions = conditions
        self._on_change = on_change
        self._parent = parent
        self._parent_bit = parent_bit
        self._summaries = 0
        """The bits that other registers explain, and that have enabled events there."""
        self._previous = self.conditions
        self.events: int = 0
        self.mapped_errors: dict[int, int] = {}
        """The bit that each of these errors sets."""
        self._set_masks()
        conditions.add_register(self)

    @property
    def conditions(self) -> int:
        """What is the case right now."""
        return self._conditions.value | self._summaries

    def preset(self) -> None:
        self._set_masks()
        self.report()

    def _set_masks(self) -> None:
        # What explains a bit in detail must reach this bit without any settings of the client
        self.enable = 0 if self._parent is None else _ALL_CONDITIONS
        self.positive_transition = _ALL_CONDITIONS
        self.negative_transition = 0

    def note_change(self) -> None:
        previous, self._previous = self._previous, self.conditions
        self.events |= self._previous & ~previous & self.positive_transition
        self.events |= previous & ~self._previous & self.negative_transition
        self.report()

    def report(self) -> None:
        """Pass a change of the events or of their mask on to the status byte."""
        if self._parent is None:
            self._on_change()
        else:
            self._parent.set_summary(self._parent_bit, bool(self.events & self.enable))

    def set_summary(self, bit: int, active: bool) -> None:
        self._summaries = self._summaries | bit if active else self._summaries & ~bit
        self.note_change()

    def note_error(self, number: int) -> None:
        """Set the bit that the client has chosen for this error, if there is one."""
        self.events |= self.mapped_errors.get(number, 0) & self.positive_transition

    def read_events(self) -> int:
        """Return the events and clear them."""
        events = self.events
        self.clear()
        return events

    def clear(self) -> None:
        self.events = 0
        self.report()


class RegisterDefinition(NamedTuple):
    """A register that explains one bit of another one in detail."""

    name: str
    parent: str
    bit: int
    conditions: Conditions


class Status:
    """The errors and events that a client has not read yet, and which of them it wants to see."""

    def __init__(
        self,
        operation: Conditions,
        questionable: Conditions,
        definitions: Sequence[RegisterDefinition] = (),
    ) -> None:
        self.errors: ErrorQueue = ErrorQueue(on_error=self._note_error)
        # A new client has not seen yet that the instrument was switched on
        self.events: Event = Event.POWER_ON
        self.event_enable = 0
        self.pending: PendingOperations = PendingOperations(self._note_completion)
        self.register_format: Word = _DEFAULT_FORMAT
        """How the client wants to get the values of the registers."""
        self.service_request_enable = 0
        self.on_service_request: Callable[[], None] | None = None
        """Called when the client should look at its status byte. A server sets it."""
        self._message_available = False
        self._reasons = 0
        self._is_requesting = False
        self.operation: ConditionEvents = ConditionEvents(operation, self.update)
        self.questionable: ConditionEvents = ConditionEvents(questionable, self.update)
        self._registers = {"OPERation": self.operation, "QUEStionable": self.questionable}
        for name, parent, bit, conditions in definitions:
            self._registers[name] = ConditionEvents(
                conditions, self.update, self._registers[parent], bit
            )

    def find_register(self, name: str) -> ConditionEvents:
        if name not in self._registers:
            raise ScpiError(-114, name)
        return self._registers[name]

    def preset(self) -> None:
        """Set the masks of the registers and of the queue as STATus:PRESet does."""
        self.errors.preset()
        for register in self._registers.values():
            register.preset()

    @property
    def message_available(self) -> bool:
        """Set by a server that knows whether the client has read its last answer."""
        return self._message_available

    @message_available.setter
    def message_available(self, value: bool) -> None:
        self._message_available = value
        # Each answer is a new reason, even if the client has not read the last one
        self._reasons &= ~StatusBit.MESSAGE_AVAILABLE
        self.update()

    def update(self) -> None:
        """Request service if there is a new reason for it (IEEE 488.2, chapter 11.3.3.1).

        Errors, conditions and answers do this by themselves, and the session after each command.
        """
        previous, self._reasons = self._reasons, self.byte & self.service_request_enable
        if not self._reasons:
            self._is_requesting = False
        elif self._reasons & ~previous and not self._is_requesting:
            self._is_requesting = True
            if self.on_service_request is not None:
                self.on_service_request()

    def poll(self, message_available: bool) -> int:
        """Return the status byte like a serial poll.

        Instead of the master summary, it tells whether the client was asked to look. This ends the
        request, and only a new reason leads to the next one.
        """
        byte = self.get_byte(message_available) & ~StatusBit.MASTER_SUMMARY
        if self._is_requesting:
            byte |= StatusBit.MASTER_SUMMARY
        self._is_requesting = False
        return int(byte)

    def _note_error(self, error: ScpiError) -> None:
        # The positive numbers belong to the instrument
        self.events |= _EVENT_OF_HUNDRED.get(-error.number // 100, Event.DEVICE_ERROR)
        self.operation.note_error(error.number)
        self.questionable.note_error(error.number)
        self.update()

    def _note_completion(self) -> None:
        # The queue passes it on to the event register
        self.errors.push(ScpiError(-800))

    def format(self, value: int) -> str:
        """Return the value of a register the way that the client wants it."""
        return _REGISTER_FORMATS[self.register_format].format(int(value))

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
        if self.questionable.events & self.questionable.enable:
            byte |= StatusBit.QUESTIONABLE
        if self.operation.events & self.operation.enable:
            byte |= StatusBit.OPERATION
        if byte & self.service_request_enable:
            byte |= StatusBit.MASTER_SUMMARY
        return int(byte)

    def read_events(self) -> int:
        """Return the Standard Event Status Register and clear it."""
        events, self.events = self.events, Event(0)
        return int(events)

    def reset(self) -> None:
        """Undo what *RST has to undo. The registers themselves are kept."""
        self.register_format = _DEFAULT_FORMAT
        self.pending.drop_request()

    def clear(self) -> None:
        self.errors.clear()
        self.pending.drop_request()
        self.events = Event(0)
        # A cleared register can cause an event in its parent, which comes before it
        for register in reversed(self._registers.values()):
            register.clear()


class _RegisterValue:
    """A number that is rounded to an integer, or one like #H7F, #Q177 or #B1111111."""

    optional = False

    def __init__(self, maximum: int) -> None:
        self._maximum = maximum

    @property
    def syntax(self) -> str:
        return "<numeric_value>"

    def parse(self, text: str) -> int:
        value = math.floor(Number().parse(text) + 0.5)
        if not 0 <= value <= self._maximum:
            raise ScpiError(-222, text)
        return value


def _add_register_query(
    instrument: "Instrument", pattern: str, read: Callable[["Context"], int]
) -> None:
    @instrument.command(pattern)
    async def query(context: "Context") -> str:
        return context.status.format(read(context))


def _add_condition_commands(instrument: "Instrument", name: str) -> None:
    """Add the commands of a register. Its name can end with # for a number."""

    def get(context: "Context") -> ConditionEvents:
        return context.status.find_register(name.replace("#", "".join(map(str, context.suffixes))))

    _add_register_query(
        instrument, f"STATus:{name}[:EVENt]?", lambda context: get(context).read_events()
    )
    _add_register_query(
        instrument, f"STATus:{name}:CONDition?", lambda context: get(context).conditions
    )

    def add_mask(mnemonic: str, attribute: str) -> None:
        @instrument.command(f"STATus:{name}:{mnemonic}", _RegisterValue(0xFFFF))
        async def set_mask(context: "Context", value: int) -> None:
            register = get(context)
            setattr(register, attribute, value & _ALL_CONDITIONS)
            register.report()

        _add_register_query(
            instrument,
            f"STATus:{name}:{mnemonic}?",
            lambda context: getattr(get(context), attribute),
        )

    add_mask("ENABle", "enable")
    add_mask("PTRansition", "positive_transition")
    add_mask("NTRansition", "negative_transition")


def _add_map_command(instrument: "Instrument", name: str) -> None:
    @instrument.command(
        f"STATus:{name}:MAP", _RegisterValue(14), Number(minimum=MIN_NUMBER, maximum=MAX_NUMBER)
    )
    async def map_error(context: "Context", bit: int, error: float) -> None:
        context.status.find_register(name).mapped_errors[round(error)] = 1 << bit


def add_register_commands(
    instrument: "Instrument",
    definitions: list[RegisterDefinition],
    bit: Operation | Questionable,
    number: int | None,
) -> Conditions:
    """Add a register that explains a bit in detail, and its commands."""
    parent = "OPERation" if isinstance(bit, Operation) else "QUEStionable"
    if bit in (Operation.INSTRUMENT_SUMMARY, Questionable.INSTRUMENT_SUMMARY):
        if number is None or not 1 <= number <= _MAX_INSTRUMENT_NUMBER:
            raise ValueError(f"The number of the instrument must be 1 to {_MAX_INSTRUMENT_NUMBER}")
        summary = f"{parent}:INSTrument"
        if not any(definition.name == summary for definition in definitions):
            definitions.append(RegisterDefinition(summary, parent, bit, Conditions()))
            _add_condition_commands(instrument, summary)
            _add_condition_commands(instrument, f"{summary}:ISUMmary#")
        name, parent, bit_value = f"{summary}:ISUMmary{number}", summary, 1 << number
    else:
        if number is not None:
            raise ValueError("Only the instrument summary has numbers")
        position = bit.bit_length() - 1
        free_bits = range(8, 13) if isinstance(bit, Operation) else range(9, 13)
        if isinstance(bit, Questionable) and bit in _REGISTER_NAMES:
            name = _REGISTER_NAMES[bit]
        elif bit.bit_count() == 1 and position in free_bits:
            name = f"BIT{position}"
        else:
            raise ValueError(f"SCPI has no register for {bit!r}")
        name, bit_value = f"{parent}:{name}", int(bit)
    if any(definition.name == name for definition in definitions):
        raise ValueError(f"There is already a register {name}")
    if ":ISUMmary" not in name:
        _add_condition_commands(instrument, name)
    conditions = Conditions()
    definitions.append(RegisterDefinition(name, parent, bit_value, conditions))
    return conditions


def add_status_commands(instrument: "Instrument") -> None:
    """Add the status commands that every instrument needs and that are the same for all."""

    for name in ("OPERation", "QUEStionable"):
        _add_condition_commands(instrument, name)
        _add_map_command(instrument, name)

    _add_register_query(instrument, "*ESE?", lambda context: context.status.event_enable)
    _add_register_query(instrument, "*ESR?", lambda context: context.status.read_events())
    _add_register_query(instrument, "*SRE?", lambda context: context.status.service_request_enable)
    _add_register_query(instrument, "*STB?", lambda context: context.status.byte)

    @instrument.command("FORMat:SREGister", Choice(*_REGISTER_FORMATS))
    async def set_register_format(context: "Context", name: Word) -> None:
        context.status.register_format = name

    @instrument.command("FORMat:SREGister?")
    async def register_format(context: "Context") -> Word:
        return context.status.register_format

    @instrument.command("STATus:PRESet")
    async def preset(context: "Context") -> None:
        context.status.preset()

    @instrument.command("*CLS")
    async def clear(context: "Context") -> None:
        context.status.clear()

    @instrument.command("*ESE", _RegisterValue(0xFF))
    async def set_event_enable(context: "Context", value: int) -> None:
        context.status.event_enable = value

    @instrument.command("*SRE", _RegisterValue(0xFF))
    async def set_service_request_enable(context: "Context", value: int) -> None:
        # The bit of the master summary itself can't be enabled
        context.status.service_request_enable = value & 0b1011_1111

    @instrument.command("*OPC")
    async def note_completion(context: "Context") -> None:
        context.status.pending.request_completion()

    @instrument.command("*OPC?")
    async def is_complete(context: "Context") -> int:
        await context.status.pending.wait()
        return 1

    @instrument.command("*WAI")
    async def wait(context: "Context") -> None:
        await context.status.pending.wait()
