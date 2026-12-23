"""SCPI over a raw TCP connection: each line is a message, and each answer is a line."""

import asyncio
import logging
import socket

from .errors import ScpiError
from .instrument import Instrument
from .session import Session

DEFAULT_PORT = 5025

_logger = logging.getLogger(__name__)


class TcpServer:
    """Lets clients send commands to an instrument over TCP.

    There is no login, so context.user is always None. Each connection is a Session of its own and
    runs its messages one after the other.
    """

    def __init__(
        self,
        instrument: Instrument,
        host: str | None = None,
        port: int = DEFAULT_PORT,
        *,
        max_message_length: int = 65536,
    ) -> None:
        """Without a host, the server listens on all interfaces. Port 0 picks a free port."""
        self._instrument = instrument
        self._host = host
        self._port = port
        self._max_message_length = max_message_length
        self._server: asyncio.Server | None = None
        self._connections: set[asyncio.Task[None]] = set()

    @property
    def port(self) -> int:
        """The port that the server listens on."""
        if self._server is None or not self._server.sockets:
            return self._port
        return self._server.sockets[0].getsockname()[1]

    async def start(self) -> None:
        """Start to listen. Raises an OSError if the port is in use."""
        if self._server is not None:
            raise RuntimeError("The server is already running")
        self._server = await asyncio.start_server(
            self._accept, self._host, self._port, limit=self._max_message_length
        )

    async def close(self) -> None:
        """Stop to listen and end all connections. Commands that are still running are cancelled."""
        if self._server is None:
            return
        self._server.close()
        for connection in self._connections:
            connection.cancel()
        await asyncio.gather(*self._connections, return_exceptions=True)
        await self._server.wait_closed()
        self._server = None

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Not a coroutine function, so that close() knows every connection from the start
        connection = asyncio.create_task(self._serve(reader, writer))
        self._connections.add(connection)

        def finish(connection: asyncio.Task[None]) -> None:
            self._connections.discard(connection)
            # Does nothing if the connection was closed properly
            writer.transport.abort()

        connection.add_done_callback(finish)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            # Notice when a client is gone without having closed the connection
            sock = writer.get_extra_info("socket")
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            await self._run_messages(reader, writer)
            writer.close()
            await writer.wait_closed()
        except OSError as error:
            _logger.info("Lost the connection to a client: %s", error)

    async def _run_messages(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        session = Session(self._instrument)
        while True:
            try:
                message = await _read_message(reader)
            except asyncio.IncompleteReadError:
                # The client closed the connection. A last message without a newline may have been
                # cut off, so it is not run.
                return
            if message is None:
                session.errors.push(ScpiError(-363))
                continue
            answer = await session.execute(message)
            if answer is not None:
                writer.write(answer.encode("ascii", "replace") + b"\n")
                await writer.drain()


async def _read_message(reader: asyncio.StreamReader) -> str | None:
    """Return the next message, or None if it was too long. In that case all of it is skipped."""
    too_long = False
    while True:
        try:
            line = await reader.readuntil(b"\n")
        except asyncio.LimitOverrunError as error:
            await reader.readexactly(error.consumed)
            too_long = True
        else:
            return None if too_long else line.decode("latin-1")
