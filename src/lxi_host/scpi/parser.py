"""Splits a program message into commands (IEEE 488.2-1992, chapter 7, and SCPI-99, chapter 6)."""

import re
from collections.abc import Iterator
from typing import NamedTuple

from .errors import ScpiError

_HEADER = re.compile(r"(\*[A-Z]\w*|:?[A-Z]\w*(:[A-Z]\w*)*)\??", re.ASCII | re.IGNORECASE)

# All control characters count as white space
WHITE_SPACE = "".join(map(chr, range(0x21)))
MAX_MNEMONIC_LENGTH = 12


class Unit(NamedTuple):
    """One command of a message. The header is complete, in upper case and starts with : or *."""

    header: str
    parameters: list[str]

    @property
    def is_query(self) -> bool:
        return self.header.endswith("?")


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
    colon. Common commands such as *CLS don't change the level. Empty commands are
    allowed, so a message can end with a semicolon.
    """
    path = ":"
    for text in _split(message, ";"):
        text = text.strip(WHITE_SPACE)
        if not text:
            continue
        header, *rest = re.split(f"[{WHITE_SPACE}]+", text, maxsplit=1)
        if not _HEADER.fullmatch(header):
            raise ScpiError(-110, header)
        if any(len(word) > MAX_MNEMONIC_LENGTH for word in re.findall(r"\w+", header)):
            raise ScpiError(-112, header)
        header = header.upper()
        if not header.startswith("*"):
            if not header.startswith(":"):
                header = path + header
            path = header[: header.rindex(":") + 1]
        parameters = [part.strip(WHITE_SPACE) for part in _split(rest[0], ",")] if rest else []
        if "" in parameters:
            raise ScpiError(-109, header)
        yield Unit(header, parameters)
