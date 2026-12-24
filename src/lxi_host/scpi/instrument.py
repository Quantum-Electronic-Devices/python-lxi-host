"""An instrument and the commands it understands."""

import inspect
import re
from collections.abc import Awaitable, Callable
from dataclasses import astuple, dataclass
from itertools import product
from typing import Any, override

from .errors import ErrorQueue, ScpiError
from .parameters import ArbitraryText, Number, Parameter, split_mnemonic
from .status import Conditions, Status, add_status_commands
from .system import add_system_commands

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
        for field in astuple(self):
            if not re.fullmatch(r"[ -~]+", field) or re.search(r"[,;]", field):
                raise ValueError(f"{field!r} must be printable ASCII without comma or semicolon")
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

    @property
    def errors(self) -> ErrorQueue:
        """The errors of this client."""
        return self.status.errors


type Handler = Callable[..., Awaitable[Any]]


class Command:
    """A pattern such as OUTPut#[:STATe], and the coroutine function to call for it."""

    def __init__(
        self,
        pattern: str,
        parameters: tuple[Parameter, ...],
        handler: Handler,
        is_background: bool = False,
    ) -> None:
        self.pattern = pattern
        self.handler = handler
        self.is_query = pattern.endswith("?")
        self.is_background = is_background
        if self.is_query and is_background:
            raise ValueError(f"{pattern}: a query can't run in the background")
        self._parameters = parameters
        optional = [parameter.optional for parameter in parameters]
        if optional != sorted(optional):
            raise ValueError(f"{pattern}: optional parameters must come last")
        self._required = optional.count(False)

        end = "?" if self.is_query else ""
        if _COMMON_PATTERN.fullmatch(pattern):
            self.spellings = {pattern}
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
        self._regex = re.compile(regex + re.escape(end), re.ASCII)

    def match(self, header: str) -> tuple[int, ...] | None:
        """Return the numeric suffixes if the header belongs to this command, or else None."""
        match = self._regex.fullmatch(header)
        return None if match is None else tuple(int(suffix or 1) for suffix in match.groups())

    @property
    def parameters(self) -> tuple[Parameter, ...]:
        return self._parameters

    def parse(self, texts: list[str]) -> list[Any]:
        """Return the values of the parameters. Optional ones that are missing are left out."""
        if len(texts) > len(self._parameters):
            raise ScpiError(-108, texts[len(self._parameters)])
        if len(texts) < self._required:
            raise ScpiError(-109)
        return [
            parameter.parse(text) for parameter, text in zip(self._parameters, texts, strict=False)
        ]


class Instrument:
    """The commands of one instrument. All its clients share it, each through its own Session."""

    def __init__(self, identity: Identity) -> None:
        self.identity = identity
        self.operation = Conditions()
        """What the instrument is doing, for STATus:OPERation. See the class Operation."""
        self.questionable = Conditions()
        """What can't be relied on, for STATus:QUEStionable. See the class Questionable."""
        self._commands: list[Command] = []
        self.command("*IDN?")(_identify)
        add_system_commands(self)
        add_status_commands(self)

    def command(
        self, pattern: str, *parameters: Parameter, background: bool = False
    ) -> Callable[[Handler], Handler]:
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

        Commands of different clients run at the same time, so the function has to use a lock
        where the hardware needs one. It must not block: use asyncio.to_thread() for blocking code.
        """

        def register(handler: Handler) -> Handler:
            if not inspect.iscoroutinefunction(handler):
                raise TypeError(f"The function for {pattern} must be defined with async def")
            command = Command(pattern, parameters, handler, background)
            for other in self._commands:
                if shared := command.spellings & other.spellings:
                    raise ValueError(f"{pattern} and {other.pattern} share {min(shared)}")
            self._commands.append(command)
            return handler

        return register

    def find(self, header: str) -> tuple[Command, tuple[int, ...]]:
        """Return the command for a complete header, and its numeric suffixes."""
        for command in self._commands:
            suffixes = command.match(header)
            if suffixes is not None:
                return command, suffixes
        raise ScpiError(-113, header)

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
