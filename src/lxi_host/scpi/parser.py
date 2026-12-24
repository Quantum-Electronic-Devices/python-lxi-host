"""Splits a program message into commands (IEEE 488.2-1992, chapter 7, and SCPI-99, chapter 6)."""

import re
from collections.abc import Iterator
from typing import NamedTuple

from .errors import ScpiError

_HEADER = re.compile(r"(\*[A-Z]\w*|:?[A-Z]\w*(:[A-Z]\w*)*)\??", re.ASCII | re.IGNORECASE)

# All control characters count as white space
WHITE_SPACE = "".join(map(chr, range(0x21)))
MAX_MNEMONIC_LENGTH = 12
# A block of binary data starts with # and the number of digits in its length
_BLOCK_START = r"(?<![^\x00-\x20,(])#[0-9]"
_LINE_PART = re.compile(rf"\"[^\"\n]*\"?|'[^'\n]*'?|\n|{_BLOCK_START}")


class Unit(NamedTuple):
    """One command of a message. The header is complete, in upper case and starts with : or *."""

    header: str
    parameters: list[str]

    @property
    def is_query(self) -> bool:
        return self.header.endswith("?")


def split(text: str, separator: str) -> Iterator[str]:
    """Split the text at each separator that is not inside a string, an expression or a block.

    The white space around each part is removed.
    """
    special = re.compile(rf"[\"'(){re.escape(separator)}]|{_BLOCK_START}")
    start = position = block_end = 0
    depth = 0
    while match := special.search(text, position):
        position = match.end()
        char = match[0]
        if char in "\"'":
            # A doubled quote stands for the quote itself. It ends and restarts the string here.
            position = text.find(char, position) + 1
            if not position:
                raise ScpiError(-151, "missing closing quote")
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char != separator:
            position = block_end = _find_block_end(text, match.start())
            if block_end > len(text):
                raise ScpiError(-161, "the block is too short")
        elif depth <= 0:
            yield _strip(text[start : match.start()], block_end - start)
            start = position
    if depth > 0:
        raise ScpiError(-102, "missing closing parenthesis")
    yield _strip(text[start:], block_end - start)


def _strip(text: str, block_end: int) -> str:
    """Remove the white space around the text, but not from the end of a block."""
    end = max(len(text.rstrip(WHITE_SPACE)), block_end)
    return text[:end].lstrip(WHITE_SPACE)


def _find_block_end(text: str, start: int) -> int:
    """Return where a block such as #15Hello ends. This can be after the end of the text."""
    digits = int(text[start + 1])
    if digits == 0:
        # The length is not known, so the block goes on until the end of the message
        return len(text)
    data = start + 2 + digits
    length = text[start + 2 : data]
    if not re.fullmatch(f"[0-9]{{{digits}}}", length):
        # The command reports the error
        return start + 2
    return data + int(length)


def find_line(text: str, start: int = 0) -> tuple[int, int]:
    """Return where the first message ends, without and with the newline after it.

    A newline in a block doesn't count. If a block is not complete, return where it ends. This is
    after the end of the text.
    """
    while match := _LINE_PART.search(text, start):
        if match[0] == "\n":
            return match.start(), match.end()
        if match[0] == "#0":
            return len(text.removesuffix("\n")), len(text)
        start = _find_block_end(text, match.start()) if match[0][0] == "#" else match.end()
    end = max(start, len(text))
    return end, end


def split_lines(text: str) -> Iterator[str]:
    """Yield the messages of a text that are not empty, without the newline after them."""
    start = 0
    while start < len(text):
        end, next_start = find_line(text, start)
        if text[start:end].strip(WHITE_SPACE):
            yield text[start:end]
        start = next_start


def parse(message: str) -> Iterator[Unit]:
    """Yield the commands of a message.

    A command after a semicolon starts at the level of the one before it, unless it begins with a
    colon. Common commands such as *CLS don't change the level. Empty commands are
    allowed, so a message can end with a semicolon.
    """
    path = ":"
    for text in split(message, ";"):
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
        parameters = list(split(rest[0], ",")) if rest else []
        if "" in parameters:
            raise ScpiError(-109, header)
        yield Unit(header, parameters)
