"""Splits a program message into commands (SCPI-99 volume 1, chapter 6)."""

import re
from collections.abc import Iterator
from typing import NamedTuple

from .errors import ScpiError

_HEADER = re.compile(r"(\*[A-Z]\w*|:?[A-Z]\w*(:[A-Z]\w*)*)\??", re.ASCII | re.IGNORECASE)


class Unit(NamedTuple):
    """One command of a message. The header is complete, in upper case and starts with : or *."""

    header: str
    parameters: list[str]


def _split(text: str, separator: str) -> Iterator[str]:
    """Split the text at each separator that is not inside a string or an expression."""
    start = 0
    depth = 0
    quote = ""
    for position, char in enumerate(text):
        if quote:
            # A doubled quote stands for the quote itself. It ends and restarts the string here.
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == separator and depth <= 0:
            yield text[start:position]
            start = position + 1
    if quote:
        raise ScpiError(-151, "missing closing quote")
    if depth > 0:
        raise ScpiError(-102, "missing closing parenthesis")
    yield text[start:]


def parse(message: str) -> Iterator[Unit]:
    """Yield the commands of a message.

    A command after a semicolon starts at the level of the one before it, unless it begins with a
    colon. Common commands such as *CLS don't change the level.
    """
    path = ":"
    if not message.strip():
        return
    for text in _split(message, ";"):
        header, *rest = text.split(maxsplit=1)[:2] or [""]
        if not _HEADER.fullmatch(header):
            raise ScpiError(-110, header) if header else ScpiError(-102, "empty command")
        header = header.upper()
        if not header.startswith("*"):
            if not header.startswith(":"):
                header = path + header
            path = header[: header.rindex(":") + 1]
        parameters = [part.strip() for part in _split(rest[0], ",")] if rest else []
        if "" in parameters:
            raise ScpiError(-109, header)
        yield Unit(header, parameters)
