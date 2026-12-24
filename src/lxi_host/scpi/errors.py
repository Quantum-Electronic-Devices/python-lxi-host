"""SCPI errors and the queue that a client reads them from (SCPI-99, chapter 21.8)."""

import re
from collections import deque
from collections.abc import Callable
from typing import override

NO_ERROR = '0,"No error"'
MIN_NUMBER = -32768
MAX_NUMBER = 32767

# The standard errors that this library raises, and those that a command is likely to need.
MESSAGES = {
    -100: "Command error",
    -101: "Invalid character",
    -102: "Syntax error",
    -103: "Invalid separator",
    -104: "Data type error",
    -108: "Parameter not allowed",
    -109: "Missing parameter",
    -110: "Command header error",
    -112: "Program mnemonic too long",
    -113: "Undefined header",
    -114: "Header suffix out of range",
    -120: "Numeric data error",
    -121: "Invalid character in number",
    -123: "Exponent too large",
    -124: "Too many digits",
    -128: "Numeric data not allowed",
    -131: "Invalid suffix",
    -134: "Suffix too long",
    -138: "Suffix not allowed",
    -141: "Invalid character data",
    -144: "Character data too long",
    -148: "Character data not allowed",
    -151: "Invalid string data",
    -158: "String data not allowed",
    -161: "Invalid block data",
    -168: "Block data not allowed",
    -170: "Expression error",
    -171: "Invalid expression",
    -178: "Expression data not allowed",
    -200: "Execution error",
    -203: "Command protected",
    -211: "Trigger ignored",
    -213: "Init ignored",
    -220: "Parameter error",
    -221: "Settings conflict",
    -222: "Data out of range",
    -223: "Too much data",
    -224: "Illegal parameter value",
    -230: "Data corrupt or stale",
    -240: "Hardware error",
    -241: "Hardware missing",
    -260: "Expression error",
    -261: "Math error in expression",
    -270: "Macro error",
    -273: "Illegal macro label",
    -275: "Macro definition too long",
    -276: "Macro recursion error",
    -277: "Macro redefinition not allowed",
    -278: "Macro header not found",
    -291: "Out of memory",
    -292: "Referenced name does not exist",
    -293: "Referenced name already exists",
    -300: "Device-specific error",
    -310: "System error",
    -350: "Queue overflow",
    -360: "Communication error",
    -363: "Input buffer overrun",
    -400: "Query error",
    -410: "Query INTERRUPTED",
    -420: "Query UNTERMINATED",
    -430: "Query DEADLOCKED",
    -440: "Query UNTERMINATED after indefinite response",
    -500: "Power on",
    -600: "User request",
    -700: "Request control",
    -800: "Operation complete",
}

_MAX_TEXT_LENGTH = 255


class ScpiError(Exception):
    """An error that is reported to the client through its error queue.

    Negative numbers are defined by SCPI, and their text is filled in. Positive numbers belong to
    the instrument and need a text. The detail says what went wrong in this particular case.
    """

    def __init__(self, number: int, detail: str = "", *, text: str | None = None) -> None:
        if text is None:
            if number not in MESSAGES:
                raise ValueError(f"SCPI error {number} needs a text")
            text = MESSAGES[number]
        self.number = number
        self.text: str = f"{text};{detail[:_MAX_TEXT_LENGTH]}" if detail else text
        super().__init__(f"{number}, {self.text}")

    @property
    def is_command_error(self) -> bool:
        """True if the message could not be understood, as opposed to not be carried out."""
        return -199 <= self.number <= -100

    @override
    def __str__(self) -> str:
        # The text can hold parts of what the client sent, so make it safe to send back.
        text = "".join(char if " " <= char <= "~" else "?" for char in self.text)
        text = text[:_MAX_TEXT_LENGTH].replace('"', '""')
        return f'{self.number},"{text}"'


class ErrorQueue:
    """The errors that a client has not read yet, oldest first."""

    def __init__(self, size: int = 20, on_error: Callable[[ScpiError], None] | None = None) -> None:
        """Each error is also given to on_error, even if the queue has no room for it."""
        self._size = size
        self._on_error = on_error
        self._errors: deque[ScpiError] = deque()
        self._enabled = 0
        """One bit for each number, starting with the lowest one."""
        self.preset()

    def __len__(self) -> int:
        return len(self._errors)

    def push(self, error: ScpiError) -> None:
        """Add an error if its number is enabled.

        If the queue is full, "Queue overflow" replaces the newest error.
        """
        errors = [error]
        if not self._enabled & _get_bits(error.number, error.number):
            pass
        elif len(self._errors) < self._size:
            self._errors.append(error)
        else:
            errors.append(ScpiError(-350))
            self._errors[-1] = errors[-1]
        if self._on_error:
            for error in errors:
                self._on_error(error)

    def pop(self) -> str:
        """Remove the oldest error and return it in the format of SYSTem:ERRor?."""
        return ",".join(map(str, self.take(1))) or NO_ERROR

    def take(self, count: int) -> list[ScpiError]:
        """Remove up to this number of errors and return them, oldest first."""
        return [self._errors.popleft() for _ in range(min(count, len(self._errors)))]

    def clear(self) -> None:
        self._errors.clear()

    def preset(self) -> None:
        """Let all errors into the queue, but no events such as "Operation complete"."""
        self.enable(MIN_NUMBER, MAX_NUMBER)
        self.disable(-899, -500)

    def enable(self, first: int, last: int) -> None:
        """Let the errors with these numbers into the queue."""
        self._enabled |= _get_bits(first, last)

    def disable(self, first: int, last: int) -> None:
        """Keep the errors with these numbers out of the queue."""
        self._enabled &= ~_get_bits(first, last)

    def get_enabled(self) -> list[tuple[int, int]]:
        """Return the ranges of the numbers that are let into the queue."""
        bits = f"{self._enabled:b}"[::-1]
        return [
            (match.start() + MIN_NUMBER, match.end() - 1 + MIN_NUMBER)
            for match in re.finditer("1+", bits)
        ]


def _get_bits(first: int, last: int) -> int:
    return (1 << (last + 1 - MIN_NUMBER)) - (1 << (first - MIN_NUMBER))
