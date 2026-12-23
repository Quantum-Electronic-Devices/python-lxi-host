"""A HiSLIP server (IVI-6.1). So far it has the synchronized mode, without locking and login."""

import asyncio
import logging
import secrets
from collections.abc import Mapping
from typing import NamedTuple

from .._server import StreamServer
from ..scpi import Instrument, ScpiError, Session
from .messages import (
    ErrorCode,
    FatalErrorCode,
    HislipError,
    Message,
    MessageType,
    read_message,
)

DEFAULT_PORT = 4880
# Major and minor version. Version 2.0 adds encryption and login.
PROTOCOL_VERSION = 0x0101

_HEADER_SIZE = 16
_MAX_ASYNC_PAYLOAD = 1024
_MAX_QUEUED_MESSAGES = 16
_MAX_REMOTE_LOCAL_CODE = 6
_SETUP_TIMEOUT = 10
_CLOSE_TIMEOUT = 5

_logger = logging.getLogger(__name__)


class HislipServer(StreamServer):
    """Lets clients send commands to one or more instruments with HiSLIP.

    The keys are the sub-addresses in lower case, such as hislip0 for the VISA address
    TCPIP::192.168.1.2::hislip0::INSTR. A client that gives none gets the first instrument. The
    server looks an instrument up when a client connects, so the mapping can change at any time.
    """

    def __init__(
        self,
        instruments: Mapping[str, Instrument],
        host: str | None = None,
        port: int = DEFAULT_PORT,
        *,
        max_message_length: int = 1 << 20,
        max_clients: int = 64,
    ) -> None:
        """Without a host, the server listens on all interfaces. Port 0 picks a free port."""
        super().__init__(host, port)
        self._instruments = instruments
        self._max_message_length = max_message_length
        self._max_clients = max_clients
        self._clients: dict[int, _Client] = {}

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # A client opens two connections: first the synchronous channel for the commands and
        # answers, then the asynchronous one for everything that must not wait for them.
        try:
            async with asyncio.timeout(_SETUP_TIMEOUT):
                message = await read_message(reader, _MAX_ASYNC_PAYLOAD)
            if message is None:
                return
            if message.type is MessageType.INITIALIZE:
                await self._serve_synchronous(message, reader, writer)
            elif message.type is MessageType.ASYNC_INITIALIZE:
                client = self._clients.get(message.parameter)
                if client is None or client.is_complete:
                    raise HislipError(
                        FatalErrorCode.INVALID_INITIALIZATION, "There is no such session"
                    )
                await client.serve_asynchronous(reader, writer)
            else:
                raise HislipError(
                    FatalErrorCode.INVALID_INITIALIZATION, "The first message must be Initialize"
                )
        except HislipError as error:
            writer.write(bytes(error.reply))
        except (TimeoutError, asyncio.IncompleteReadError):
            _logger.info("A client did not complete its first message")

    async def _serve_synchronous(
        self, message: Message, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        name = message.payload.decode("latin-1").lower()
        instrument = self._instruments.get(name or next(iter(self._instruments), ""))
        if instrument is None:
            raise HislipError(
                FatalErrorCode.INVALID_INITIALIZATION, f"There is no instrument {name}"
            )
        if len(self._clients) >= self._max_clients:
            raise HislipError(FatalErrorCode.TOO_MANY_CLIENTS, "Too many clients")
        session_id = secrets.randbelow(1 << 16)
        while session_id in self._clients:
            session_id = secrets.randbelow(1 << 16)
        client = _Client(Session(instrument), reader, writer, self._max_message_length)
        self._clients[session_id] = client
        try:
            version = min(message.parameter >> 16, PROTOCOL_VERSION)
            response = Message(
                MessageType.INITIALIZE_RESPONSE, parameter=version << 16 | session_id
            )
            writer.write(bytes(response))
            await client.serve_synchronous()
        finally:
            del self._clients[session_id]


class _Entry(NamedTuple):
    """A message that waits for its turn."""

    clears: int
    """The number of device clears before it. The next device clear makes it obsolete."""
    message: Message
    is_incomplete: bool = False
    """True if the payload was too large and is lost."""


class _Client:
    """The two channels of one client.

    One task reads the synchronous channel and puts the messages into a queue. A second one runs
    them. The asynchronous channel has a task of its own, so it answers while a command runs.
    """

    def __init__(
        self,
        session: Session,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        max_message_length: int,
    ) -> None:
        self._session = session
        self._status = session.status
        self._reader = reader
        self._writer = writer
        self._async_writer: asyncio.StreamWriter | None = None
        self._max_message_length = max_message_length
        self._max_answer_payload = max_message_length

        # None marks the end of the connection
        self._queue: asyncio.Queue[_Entry | None] = asyncio.Queue(_MAX_QUEUED_MESSAGES)
        self._interrupting: _Entry | None = None
        self._clears = 0
        self._is_clearing = False
        self._last_id: int | None = None

    @property
    def is_complete(self) -> bool:
        """True once the client has opened the asynchronous channel."""
        return self._async_writer is not None

    async def serve_synchronous(self) -> None:
        """Run until the client closes the connection and all its commands have ended."""
        runner = asyncio.create_task(self._run_messages())
        setup_timer = asyncio.get_running_loop().call_later(_SETUP_TIMEOUT, self._check_setup)
        try:
            await self._read_synchronous()
            await self._queue.put(None)
            await runner
        finally:
            setup_timer.cancel()
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)
            if self._async_writer is not None:
                self._async_writer.close()

    def _check_setup(self) -> None:
        if not self.is_complete:
            self._writer.transport.abort()

    async def _read_synchronous(self) -> None:
        while True:
            try:
                message = await read_message(self._reader, self._max_message_length)
                if message is None:
                    return
                await self._receive(message)
            except HislipError as error:
                await self._send(self._writer, error.reply)
                if error.is_fatal:
                    await self._send(self._async_writer, error.reply)
                    return
                if (
                    error.type_number in (MessageType.DATA, MessageType.DATA_END)
                    and not self._is_clearing
                ):
                    # Without this part, the program message could mean something else
                    message = Message(MessageType(error.type_number))
                    await self._queue.put(_Entry(self._clears, message, is_incomplete=True))
            except (OSError, asyncio.IncompleteReadError) as error:
                _logger.info("Lost the connection to a client: %s", error)
                return

    async def _receive(self, message: Message) -> None:
        if not self.is_complete:
            raise HislipError(
                FatalErrorCode.CHANNELS_NOT_ESTABLISHED, "The asynchronous channel is missing"
            )
        match message.type:
            case MessageType.DATA | MessageType.DATA_END | MessageType.TRIGGER:
                if self._is_clearing:
                    return
                self._last_id = message.parameter
                if self._status.message_available and not message.control_code & 1:
                    # The client did not wait for the answer, and drops it by itself
                    self._session.errors.push(ScpiError(-410))
                self._status.message_available = False
            case MessageType.DEVICE_CLEAR_COMPLETE:
                self._is_clearing = False
                self._last_id = None
            case _:
                _handle_other(message)
                return
        await self._queue.put(_Entry(self._clears, message))

    async def _run_messages(self) -> None:
        program = bytearray()
        is_too_long = False
        while (entry := await self._next_entry()) is not None:
            message = entry.message
            if message.type is MessageType.DEVICE_CLEAR_COMPLETE:
                program.clear()
                is_too_long = False
                # The client proposes a mode. There is only the synchronized one, which is 0.
                await self._send(self._writer, Message(MessageType.DEVICE_CLEAR_ACKNOWLEDGE))
                continue
            if entry.clears != self._clears:
                continue
            if message.type is MessageType.TRIGGER:
                await self._run("*TRG", message.parameter)
                continue
            program += message.payload
            if entry.is_incomplete or len(program) > self._max_message_length:
                is_too_long = True
            if is_too_long:
                program.clear()
            if message.type is MessageType.DATA_END:
                if is_too_long:
                    self._session.errors.push(ScpiError(-363))
                text = program.decode("latin-1")
                program.clear()
                is_too_long = False
                await self._run(text, message.parameter)

    async def _next_entry(self) -> _Entry | None:
        entry, self._interrupting = self._interrupting, None
        return entry or await self._queue.get()

    async def _run(self, text: str, message_id: int) -> None:
        """Run a program message and send the answer, unless the client does not wait for it."""
        clears = self._clears
        answer = None
        for line in text.split("\n"):
            if not line.strip():
                continue
            if answer is not None:
                self._session.errors.push(ScpiError(-410))
            answer = await self._session.execute(line)
            if self._clears != clears:
                return
        if answer is None:
            return
        if not self._queue.empty():
            # The client has already sent something else instead of reading the answer
            self._interrupting = self._queue.get_nowait()
            if self._interrupting is None:
                self._queue.put_nowait(None)
            else:
                self._session.errors.push(ScpiError(-410))
                next_id = self._interrupting.message.parameter
                await self._send(self._writer, Message(MessageType.INTERRUPTED, 0, next_id))
                await self._send(
                    self._async_writer, Message(MessageType.ASYNC_INTERRUPTED, 0, next_id)
                )
                return
        await self._send_answer(answer.encode("ascii", "replace") + b"\n", message_id)

    async def _send_answer(self, answer: bytes, message_id: int) -> None:
        clears = self._clears
        self._status.message_available = True
        while self._clears == clears:
            part = answer[: self._max_answer_payload]
            answer = answer[self._max_answer_payload :]
            message_type = MessageType.DATA if answer else MessageType.DATA_END
            await self._send(self._writer, Message(message_type, 0, message_id, part))
            if not answer:
                return

    async def _send(self, writer: asyncio.StreamWriter | None, message: Message) -> None:
        if writer is None:
            return
        try:
            writer.write(bytes(message))
            await writer.drain()
        except OSError:
            # The client is gone. What it sent before is still carried out.
            pass

    async def serve_asynchronous(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Answer on the asynchronous channel until one of the channels is closed."""
        self._async_writer = writer
        await self._send(writer, Message(MessageType.ASYNC_INITIALIZE_RESPONSE))
        try:
            while True:
                try:
                    message = await read_message(reader, _MAX_ASYNC_PAYLOAD)
                    if message is None:
                        return
                    reply = self._receive_asynchronous(message)
                except HislipError as error:
                    if error.is_fatal:
                        await self._send(self._writer, error.reply)
                        await self._send(writer, error.reply)
                        return
                    reply = error.reply
                if reply is not None:
                    await self._send(writer, reply)
        except asyncio.IncompleteReadError:
            return
        finally:
            # The client closes both channels, but commands can still be on their way on the other
            asyncio.get_running_loop().call_later(_CLOSE_TIMEOUT, self._writer.transport.abort)

    def _receive_asynchronous(self, message: Message) -> Message | None:
        match message.type:
            case MessageType.ASYNC_MAXIMUM_MESSAGE_SIZE:
                if len(message.payload) != 8:
                    raise HislipError(ErrorCode.UNIDENTIFIED, "The size must have 8 bytes")
                size = int.from_bytes(message.payload, "big")
                # Whether the size includes the header is not clear, so assume the worse case
                self._max_answer_payload = min(
                    max(size - _HEADER_SIZE, 1), self._max_message_length
                )
                return Message(
                    MessageType.ASYNC_MAXIMUM_MESSAGE_SIZE_RESPONSE,
                    payload=self._max_message_length.to_bytes(8, "big"),
                )
            case MessageType.ASYNC_STATUS_QUERY:
                if message.control_code & 1 or message.parameter != self._last_id:
                    # The client has read the answer, or does not know yet that there is one
                    is_available = False
                else:
                    is_available = self._status.message_available
                if message.control_code & 1:
                    self._status.message_available = False
                return Message(
                    MessageType.ASYNC_STATUS_RESPONSE, self._status.get_byte(is_available)
                )
            case MessageType.ASYNC_DEVICE_CLEAR:
                self._clears += 1
                self._is_clearing = True
                self._session.device_clear()
                self._status.message_available = False
                return Message(MessageType.ASYNC_DEVICE_CLEAR_ACKNOWLEDGE)
            case MessageType.ASYNC_REMOTE_LOCAL_CONTROL:
                # There is no front panel that could be locked
                if message.control_code > _MAX_REMOTE_LOCAL_CODE:
                    raise HislipError(
                        ErrorCode.UNKNOWN_CONTROL_CODE,
                        f"Unknown control code {message.control_code}",
                    )
                return Message(MessageType.ASYNC_REMOTE_LOCAL_RESPONSE)
            case _:
                _handle_other(message)
                return None


def _handle_other(message: Message) -> None:
    """Handle a message that is the same on both channels, or that has no place there."""
    match message.type:
        case MessageType.ERROR:
            _logger.info("A client reported an error: %r", message.payload)
        case MessageType.FATAL_ERROR:
            raise ConnectionAbortedError(f"The client reported {message.payload!r}")
        case MessageType.INITIALIZE | MessageType.ASYNC_INITIALIZE:
            raise HislipError(
                FatalErrorCode.INVALID_INITIALIZATION, "The session is already initialized"
            )
        case _:
            raise HislipError(
                ErrorCode.UNKNOWN_MESSAGE_TYPE, f"{message.type.name} is not supported here"
            )
