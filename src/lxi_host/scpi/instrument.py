"""An instrument and the commands it understands."""

import inspect
import math
import re
import weakref
from collections.abc import Awaitable, Callable, MutableMapping, Sequence
from dataclasses import astuple, dataclass, field
from datetime import UTC, datetime
from itertools import product
from typing import Concatenate, override

from .clock import add_clock_commands
from .errors import ErrorQueue, ScpiError
from .formats import NumberFormat, Numbers
from .help import add_help_commands
from .lock import add_lock_commands
from .macros import Macros, add_macro_commands
from .memory import add_memory_commands
from .parameters import ArbitraryText, Number, Parameter, split_mnemonic
from .password import add_password_commands
from .status import (
    Conditions,
    Operation,
    Questionable,
    RegisterDefinition,
    Status,
    add_register_commands,
    add_status_commands,
)
from .steps import Step, add_step_commands
from .system import add_system_commands
from .units import LocalUnit, Units, add_local_unit_command, add_unit_commands

_MAX_IDENTITY_LENGTH = 72

_COMMON_PATTERN = re.compile(r"\*[A-Z]+\??")
_PATTERN = re.compile(r"(\[:?[A-Za-z]\w*#?:?\]|:?[A-Za-z]\w*#?)+\??", re.ASCII)
_NODE = re.compile(r"(\[?):?([A-Za-z]\w*)(#?)", re.ASCII)


@dataclass(frozen=True)
class Identity:
    """The answer to *IDN?. Use 0 for a serial number or firmware that is not known."""

    manufacturer: str
    model: str
    serial_number: str
    firmware: str

    def __post_init__(self) -> None:
        for text in astuple(self):
            if not re.fullmatch(r"[ -~]+", text) or re.search(r"[,;]", text):
                raise ValueError(f"{text!r} must be printable ASCII without comma or semicolon")
        if len(str(self)) > _MAX_IDENTITY_LENGTH:
            raise ValueError(f"{self} is longer than {_MAX_IDENTITY_LENGTH} characters")

    @override
    def __str__(self) -> str:
        return ",".join(astuple(self))


@dataclass(frozen=True)
class Context:
    """Who sent a command, and how."""

    instrument: "Instrument"
    user: str | None
    """The name of the logged-in user, or None if the client did not log in."""
    status: Status
    """The errors and status registers of this client."""
    suffixes: tuple[int, ...] = ()
    """The number for each # in the pattern of the command. It is 1 if the client left it out."""

    format: NumberFormat = field(default_factory=NumberFormat)
    """How the client wants to get lists of numbers. See add_format_commands()."""
    macros: Macros = field(default_factory=Macros)
    """The macros of this client."""

    units: Units = field(default_factory=Units)
    """The units that the client has chosen. See Instrument.add_unit_commands()."""

    @property
    def errors(self) -> ErrorQueue:
        """The errors of this client."""
        return self.status.errors


# The parameters of the command follow, and there is no exact type for "any parameters"
type Handler = Callable[Concatenate[Context, ...], Awaitable[object]]  # type: ignore[explicit-any]


class Command:
    """A pattern such as OUTPut#[:STATe], and the coroutine function to call for it."""

    def __init__(
        self,
        pattern: str,
        parameters: tuple[Parameter, ...],
        handler: Handler,
        is_background: bool = False,
        ignores_lock: bool = False,
        is_protected: bool = False,
    ) -> None:
        self.pattern = pattern
        self.handler = handler
        self.is_query: bool = pattern.endswith("?")
        self.is_background = is_background
        self.ignores_lock: bool = ignores_lock or self.is_query
        """Whether clients can use it while another client has locked the instrument."""
        self.is_protected = is_protected
        """Whether a client needs the password first."""
        if self.is_query and is_background:
            raise ValueError(f"{pattern}: a query can't run in the background")
        self._parameters = parameters
        optional = [parameter.optional for parameter in parameters]
        if optional != sorted(optional):
            raise ValueError(f"{pattern}: optional parameters must come last")
        self._required = optional.count(False)
        if any(isinstance(parameter, Numbers) for parameter in parameters[:-1]):
            raise ValueError(f"{pattern}: Numbers must be the last parameter")
        steps = [parameter.step for parameter in parameters if isinstance(parameter, Number)]
        if any(steps) and (len(parameters) > 1 or self.is_query):
            raise ValueError(f"{pattern}: only a command with one parameter can have steps")
        self.step: Step | None = steps[0] if steps else None
        """What UP and DOWN do, or None if clients can't write them."""

        end = "?" if self.is_query else ""
        if _COMMON_PATTERN.fullmatch(pattern):
            self.spellings: set[str] = {pattern}
            self.suffix_count: int = 0
            self._regex = re.compile(re.escape(pattern))
            return
        if not _PATTERN.fullmatch(pattern):
            raise ValueError(f"{pattern!r} is not a valid command pattern")
        nodes = []
        regex = ""
        for bracket, mnemonic, number in _NODE.findall(pattern):
            forms = sorted({f":{form}" for form in split_mnemonic(mnemonic)})
            node = f"(?:{'|'.join(forms)})" + (r"(\d{0,9})" if number else "")
            regex += f"(?:{node})?" if bracket else node
            nodes.append([*forms, ""] if bracket else forms)
        self.spellings = {"".join(node) + end for node in product(*nodes)}
        if end in self.spellings:
            raise ValueError(f"{pattern!r} needs a part that is not optional")
        self.suffix_count = pattern.count("#")
        self._regex = re.compile(regex + re.escape(end), re.ASCII)

    def match(self, header: str) -> tuple[int, ...] | None:
        """Return the numeric suffixes if the header belongs to this command, or else None."""
        match = self._regex.fullmatch(header)
        return None if match is None else tuple(int(suffix or 1) for suffix in match.groups())

    @property
    def parameters(self) -> tuple[Parameter, ...]:
        return self._parameters

    @property
    def syntax(self) -> str:
        """The parameters as they are written in the SCPI standard, such as <string>[,ON|OFF]."""
        text = ""
        for index, parameter in enumerate(self._parameters):
            text += "[" * parameter.optional + "," * (index > 0) + parameter.syntax
        return text + "]" * (len(self._parameters) - self._required)

    def format_header(self, suffixes: list[str]) -> str:
        """Return the complete header, such as :OUTPut1[:STATe], with these numeric suffixes."""
        if self.pattern.startswith("*"):
            return self.pattern
        numbers = iter(suffixes)
        header = ""
        for bracket, mnemonic, number in _NODE.findall(self.pattern):
            node = f":{mnemonic}{next(numbers) if number else ''}"
            header += f"[{node}]" if bracket else node
        return header + "?" * self.is_query

    def parse(self, texts: list[str], number_format: NumberFormat, units: Units) -> list[object]:
        """Return the values of the parameters. Optional ones that are missing are left out."""
        if len(texts) < self._required:
            raise ScpiError(-109)
        count = len(self._parameters)
        last = self._parameters[-1] if self._parameters else None
        if isinstance(last, Numbers) and len(texts) >= count:
            values = units.parse(self._parameters, texts[: count - 1])
            unit = units.find(last.unit)
            numbers = last.parse_all(texts[count - 1 :], number_format, unit, units.impedance)
            return [*values, numbers]
        if len(texts) > count:
            raise ScpiError(-108, texts[count])
        return units.parse(self._parameters, texts)


class Instrument:
    """The commands of one instrument. All its clients share it, each through its own Session."""

    def __init__(self, identity: Identity, *, impedance: float | None = None) -> None:
        self.identity = identity
        self._impedance = impedance
        if impedance is not None:
            self.impedance = impedance
        self.operation: Conditions = Conditions()
        """What the instrument is doing, for STATus:OPERation. See the class Operation."""
        self.questionable: Conditions = Conditions()
        """What can't be relied on, for STATus:QUEStionable. See the class Questionable."""
        self.registers: list[RegisterDefinition] = []
        """See add_status_register()."""
        self.reset_functions: list[Callable[[], Awaitable[None]]] = []
        """The library calls them before the function that the program has for *RST."""
        self.unlocked_clients: weakref.WeakSet[Status] = weakref.WeakSet()
        """The status of each client that has sent the password. See add_password_commands()."""
        self._commands: list[Command] = []
        self.command("*IDN?")(_identify)
        add_system_commands(self)
        add_status_commands(self)
        add_help_commands(self)
        add_macro_commands(self)
        for command in self._commands:
            # They only affect the client itself
            command.ignores_lock = True
        self.lock_owner: Status | None = None
        """The status of the client that has locked the instrument. See add_lock_commands()."""
        self.default_units: dict[str, str] = {}
        """The units of the clients that have not chosen others. See add_unit_commands()."""
        self.local_units: list[LocalUnit] = []
        """See add_local_unit_command()."""

    @property
    def impedance(self) -> float | None:
        """The impedance in ohm. With it, clients can write a power in V, and a voltage in W.

        The voltage is the effective one. The program can change the impedance at any time, for
        example with a command for OUTPut:IMPedance. But if there was none, call
        add_unit_commands() afterwards, so that clients can choose these units there too.
        """
        return self._impedance

    @impedance.setter
    def impedance(self, impedance: float) -> None:
        if not 0 < impedance < math.inf:
            raise ValueError("the impedance must be a positive number")
        self._impedance = impedance

    def command[H: Handler](
        self,
        pattern: str,
        *parameters: Parameter,
        background: bool = False,
        ignores_lock: bool = False,
        protected: bool = False,
    ) -> Callable[[H], H]:
        """Call the decorated coroutine function when a client sends this command.

        In the pattern, upper case letters are the short form, brackets mark a part that can be
        left out, and # marks a numeric suffix: OUTPut#[:STATe]. It ends in ? for a query.

        For a command such as SOURce:VOLTage with a Number, clients can also query the limits, with
        SOURce:VOLTage? MAX. If there is a query without parameters, the library answers this.

        The function is called with a Context and the value of each parameter. A query returns a
        number, a bool, a str, a Word, bytes, a list of them, or ArbitraryText. To report an error,
        raise a ScpiError.

        The next command of a client waits until the function has ended. For something that takes
        long, such as a sweep, use background=True. Then the client can do other things in the
        meantime, and wait for the end with *OPC, *OPC? or *WAI.

        Queries, and commands with ignores_lock=True, also work while another client has locked the
        instrument, see add_lock_commands(). With protected=True, clients have to send a password
        first, see add_password_commands().

        Commands of different clients run at the same time, so the function has to use a lock
        where the hardware needs one. It must not block: use asyncio.to_thread() for blocking code.
        """

        def register(handler: H) -> H:
            # Without the variable, type checkers would forget the exact type of the function
            is_coroutine_function = inspect.iscoroutinefunction(handler)
            if not is_coroutine_function:
                raise TypeError(f"The function for {pattern} must be defined with async def")
            command = Command(pattern, parameters, handler, background, ignores_lock, protected)
            for other in self._commands:
                if shared := command.spellings & other.spellings:
                    raise ValueError(f"{pattern} and {other.pattern} share {min(shared)}")
            self._commands.append(command)
            for parameter in parameters:
                if isinstance(parameter, Number) and parameter.step:
                    add_step_commands(self, pattern, parameter.step, parameter.unit)
            return handler

        return register

    def add_status_register(
        self, bit: Operation | Questionable, number: int | None = None
    ) -> Conditions:
        """Add a register that tells clients in detail what one bit stands for.

        The program sets the 15 bits of the result as it needs them. If one of them is set, clients
        see it in STATus:QUEStionable:VOLTage, for example, and also the bit VOLTAGE in
        STATus:QUEStionable. The bits that are free for the instrument have the names BIT8 to BIT12.

        For INSTRUMENT_SUMMARY, the number is the one of a logical instrument, and the register is
        STATus:QUEStionable:INSTrument:ISUMmary1. Add all registers before the servers start.
        """
        return add_register_commands(self, self.registers, bit, number)

    @property
    def commands(self) -> list[Command]:
        """All commands that clients can use."""
        return self._commands.copy()

    def add_lock_commands(self) -> None:
        """Let clients lock the instrument with SYSTem:LOCK:REQuest? (SCPI-99, chapter 21.14).

        Then other clients can only use queries, commands with ignores_lock=True and the commands
        of the library. The lock ends with SYSTem:LOCK:RELease or with the connection. It is
        independent of the locks of HiSLIP and VXI-11 and works between all servers.
        """
        add_lock_commands(self)

    def add_memory_commands(
        self,
        settings: Sequence[str],
        count: int = 10,
        memories: MutableMapping[int, str] | None = None,
    ) -> None:
        """Let clients save these settings with *SAV, restore them with *RCL and read them all.

        The settings are commands such as SOURce:VOLTage or OUTPut2, with a query for each of them.
        They are restored in the order in which they are given here.

        The memories have the numbers from 0 to count - 1, and all clients share them. They are lost
        when the program ends, unless it gives a mapping of its own.
        """
        add_memory_commands(self, settings, count, {} if memories is None else memories)

    def add_password_commands(
        self,
        check_password: Callable[[str], Awaitable[bool]],
        change_password: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        """Let clients use the commands with protected=True after SYSTem:PASSword.

        The first function returns whether the password is right. With the second one, clients can
        also change it. Without encryption, everyone in the network can read the password.
        """
        add_password_commands(self, check_password, change_password)

    def add_clock_commands(
        self,
        set_time: Callable[[datetime], Awaitable[None]] | None = None,
        get_time: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Let clients read the clock with SYSTem:DATE?, :TIME? and :TZONe?, and set the time zone.

        By default, it is the clock of the computer. With set_time, clients can also set the clock.
        """
        add_clock_commands(self, get_time, set_time)

    def add_unit_commands(self, *units: str) -> None:
        """Let each client choose its units with commands such as UNIT:POWer (SCPI-99, chapter 25).

        There is a command for the quantity of each unit given here, and these are the units that
        apply until the client chooses others, or sends *RST. With "DBM" and "CEL", clients write
        and read each power in dBm and each temperature in degree Celsius.

        The functions still get each Number, and the Numbers of a list, in the unit of the
        parameter. They also answer in this unit if there is a command that sets the same value:
        the library converts the answer of SOURce:POWer? as SOURce:POWer needs it. All other
        queries, and those that use context.format, have to return context.units.convert(2.5, "W").
        """
        self.default_units.update(add_unit_commands(self, units))

    def add_local_unit_command(self, path: str, unit: str) -> None:
        """Let each client choose another unit for one part of the instrument.

        With "SOURce:VOLTage" and "DBUV", the command is SOURce:VOLTage:UNIT. It applies to
        SOURce:VOLTage and all commands below it, and comes before UNIT:VOLTage. The unit given here
        applies until the client chooses. If the path has numeric suffixes, each of them has its
        own unit.
        """
        self.local_units.append(add_local_unit_command(self, path, unit))

    def find_setting(self, header: str) -> tuple[Parameter, ...]:
        """Return the parameters of the command that sets what this query returns."""
        try:
            return self.find(header.removesuffix("?"))[0].parameters
        except ScpiError:
            return ()

    def find(self, header: str) -> tuple[Command, tuple[int, ...]]:
        """Return the command for a complete header, and its numeric suffixes."""
        for command in self._commands:
            suffixes = command.match(header)
            if suffixes is not None:
                return command, suffixes
        raise ScpiError(-113, header)

    def check_access(self, command: Command, client: Status) -> None:
        """Raise a ScpiError if the client may not use the command now."""
        if command.is_protected and client not in self.unlocked_clients:
            raise ScpiError(-203, "it needs the password")

    def find_limits(self, header: str, names: list[str]) -> list[float]:
        """Return the limits for a query such as VOLT? MAX, from the command that sets the value.

        If it has several parameters, the client has to give a name for each of them.
        """
        try:
            command, _ = self.find(header.removesuffix("?"))
        except ScpiError:
            raise ScpiError(-108, names[0]) from None
        numbers = [item for item in command.parameters if isinstance(item, Number)]
        if len(numbers) != len(command.parameters) or len(names) > len(numbers):
            raise ScpiError(-108, names[0])
        if len(names) < len(numbers):
            raise ScpiError(-109)
        return [number.find_limit(name) for number, name in zip(numbers, names, strict=True)]


async def _identify(context: Context) -> ArbitraryText:
    return ArbitraryText(context.instrument.identity)
