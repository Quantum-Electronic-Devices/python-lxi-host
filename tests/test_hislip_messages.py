import asyncio
from typing import cast

import pytest

from lxi_host.hislip import (
    ErrorCode,
    FatalErrorCode,
    HislipError,
    Message,
    MessageType,
    read_message,
)

INITIALIZE = bytes.fromhex("4853 00 00 02005858 0000000000000007") + b"hislip0"


def read_all(data: bytes, max_payload: int = 1000) -> list[HislipError | Message]:
    """Read until the connection ends. Return the messages and errors in order."""

    async def scenario() -> list[HislipError | Message]:
        reader = asyncio.StreamReader()
        reader.feed_data(data)
        reader.feed_eof()
        results: list[HislipError | Message] = []
        while True:
            try:
                message = await read_message(reader, max_payload)
            except HislipError as error:
                results.append(error)
                if error.is_fatal:
                    return results
            else:
                if message is None:
                    return results
                results.append(message)

    return asyncio.run(scenario())


def test_format_on_the_network() -> None:
    message = Message(MessageType.INITIALIZE, 0, 0x02005858, b"hislip0")
    assert bytes(message) == INITIALIZE
    assert read_all(INITIALIZE) == [message]


def test_several_messages_in_a_row() -> None:
    messages = [
        Message(MessageType.DATA, 1, 0xFFFFFF00, b"*ID"),
        Message(MessageType.DATA_END, 0, 0xFFFFFF02, b"N?\n"),
        Message(MessageType.TRIGGER),
    ]
    assert read_all(b"".join(map(bytes, messages))) == messages


def test_wrong_prologue_is_fatal() -> None:
    (error,) = read_all(b"GET / HTTP/1.1\r\n\r\n")
    assert isinstance(error, HislipError)
    assert error.code is FatalErrorCode.POORLY_FORMED_HEADER
    assert error.reply == Message(
        MessageType.FATAL_ERROR, 1, payload=b"The message must start with HS"
    )


@pytest.mark.parametrize(
    ("number", "code"),
    [
        (39, ErrorCode.UNKNOWN_MESSAGE_TYPE),
        (127, ErrorCode.UNKNOWN_MESSAGE_TYPE),
        (128, ErrorCode.UNKNOWN_VENDOR_MESSAGE),
        (255, ErrorCode.UNKNOWN_VENDOR_MESSAGE),
    ],
)
def test_unknown_message_is_skipped_with_its_payload(number: int, code: ErrorCode) -> None:
    error, message = read_all(
        bytes(Message(cast(MessageType, number), payload=b"HS??")) + INITIALIZE
    )
    assert isinstance(error, HislipError) and isinstance(message, Message)
    assert (error.code, error.is_fatal) == (code, False)
    assert error.reply.type is MessageType.ERROR
    assert bytes(message) == INITIALIZE


def test_too_large_message_is_skipped() -> None:
    large = bytes(Message(MessageType.DATA, payload=bytes(200_000)))
    error, message = read_all(large + INITIALIZE)
    assert isinstance(error, HislipError) and isinstance(message, Message)
    assert error.code is ErrorCode.MESSAGE_TOO_LARGE
    assert bytes(message) == INITIALIZE


@pytest.mark.parametrize("length", [1, 15, 16, 20])
def test_connection_ends_inside_a_message(length: int) -> None:
    with pytest.raises(asyncio.IncompleteReadError):
        read_all(INITIALIZE[:length])
    with pytest.raises(asyncio.IncompleteReadError):
        read_all(INITIALIZE[:length], max_payload=2)
