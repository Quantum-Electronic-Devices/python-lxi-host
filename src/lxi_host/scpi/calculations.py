"""Calculations as a number, such as (2*3+1) (SCPI-99, chapter 8.3.1)."""

import re
from collections.abc import Callable
from decimal import Decimal

from .errors import ScpiError

_TOKEN = re.compile(
    r"""
    (?P<number>(?:\d+\.?\d*|\.\d+)(?:E[+-]?\d+)?)
    |\#(?P<base>[HQB])(?P<digits>[0-9A-F]+)
    |(?P<word>[A-Z]\w*)
    |(?P<symbol>[-+*/^()])
    """,
    re.VERBOSE | re.ASCII,
)
_BASES = {"H": 16, "Q": 8, "B": 2}
# The operators with a higher number come first
_PRECEDENCE = {"^": 6, "*": 5, "/": 5, "MOD": 5, "DIV": 5, "+": 4, "-": 4, "AND": 2}
_PRECEDENCE |= {"OR": 1, "EXOR": 1}
_NOT_PRECEDENCE = 3
_MAX_DEPTH = 50
# The numbers in SCPI are smaller than this
_LIMIT = 10**38


def calculate(text: str, find_value: Callable[[str], Decimal]) -> Decimal:
    """Return the result of a calculation in parentheses, in upper case.

    The function returns the value of a word such as MAX, or raises a ScpiError.
    """
    calculation = _Calculation(text, find_value)
    try:
        return calculation.run()
    except ArithmeticError:
        raise ScpiError(-261, text) from None


class _Calculation:
    def __init__(self, text: str, find_value: Callable[[str], Decimal]) -> None:
        self._text = text
        self._find_value = find_value
        self._depth = 0
        self._tokens: list[Decimal | str] = []
        """The words that are not operators are already replaced by their values."""
        position = 0
        while position < len(text):
            match = _TOKEN.match(text, position)
            if match:
                self._tokens.append(self._read(match))
                position = match.end()
            elif text[position] <= " ":
                position += 1
            else:
                raise self._error()
        # The next one is at the end
        self._tokens.reverse()

    def _error(self) -> ScpiError:
        return ScpiError(-171, self._text)

    def _read(self, match: re.Match[str]) -> Decimal | str:
        if match["number"]:
            return Decimal(match["number"])
        if match["base"]:
            try:
                return Decimal(int(match["digits"], _BASES[match["base"]]))
            except ValueError:
                raise self._error() from None
        word = match[0]
        if match["symbol"] or word == "NOT" or word in _PRECEDENCE:
            return word
        return self._find_value(word)

    def run(self) -> Decimal:
        result = self._read_operand()
        if self._tokens:
            raise self._error()
        return result

    def _read_operand(self) -> Decimal:
        self._depth += 1
        if self._depth > _MAX_DEPTH or not self._tokens:
            raise self._error()
        token = self._tokens.pop()
        if isinstance(token, Decimal):
            value = token
        elif token == "(":
            value = self._read_operation(0)
            if not self._tokens or self._tokens.pop() != ")":
                raise self._error()
        elif token == "-":
            value = -self._read_operand()
        elif token == "+":
            value = self._read_operand()
        elif token == "NOT":
            value = Decimal(~_to_int(self._read_operation(_NOT_PRECEDENCE)))
        else:
            raise self._error()
        self._depth -= 1
        return value

    def _read_operation(self, precedence: int) -> Decimal:
        """Calculate until an operator that has a lower precedence."""
        value = self._read_operand()
        while self._tokens:
            operator = self._tokens[-1]
            if isinstance(operator, Decimal):
                raise self._error()
            if _PRECEDENCE.get(operator, -1) < precedence:
                break
            self._tokens.pop()
            value = _apply(operator, value, self._read_operation(_PRECEDENCE[operator] + 1))
        return value


def _apply(operator: str, left: Decimal, right: Decimal) -> Decimal:
    match operator:
        case "+":
            return left + right
        case "-":
            return left - right
        case "*":
            return left * right
        case "/":
            return left / right
        case "^":
            return left**right
        case "MOD":
            return left % right
        case "DIV":
            return left // right
        case "AND":
            return Decimal(_to_int(left) & _to_int(right))
        case "OR":
            return Decimal(_to_int(left) | _to_int(right))
        case _:
            return Decimal(_to_int(left) ^ _to_int(right))


def _to_int(value: Decimal) -> int:
    """Return the number for the operators that work on its bits."""
    if abs(value) >= _LIMIT:
        raise ArithmeticError
    return round(value)
