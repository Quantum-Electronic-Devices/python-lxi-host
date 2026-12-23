"""What the TCP servers of this library have in common."""

import asyncio
import logging
import socket
import ssl

_logger = logging.getLogger(__name__)

# close() has to wait for clients that have not finished the TLS handshake
_HANDSHAKE_TIMEOUT = 5


class StreamServer:
    """A TCP server. A subclass handles a connection in serve()."""

    def __init__(self, host: str | None, port: int, *, buffer_size: int = 65536) -> None:
        """Without a host, the server listens on all interfaces. Port 0 picks a free port."""
        self._host = host
        self._port = port
        self._buffer_size = buffer_size
        self._server: asyncio.Server | None = None
        self._listening_context: ssl.SSLContext | None = None
        """If a subclass sets this, all connections are encrypted from the start."""
        self._connections: set[asyncio.Task[None]] = set()

    @property
    def port(self) -> int:
        """The port that the server listens on."""
        if self._server is None or not self._server.sockets:
            return self._port
        port: int = self._server.sockets[0].getsockname()[1]
        return port

    async def start(self) -> None:
        """Start to listen. Raises an OSError if the port is in use."""
        if self._server is not None:
            raise RuntimeError("The server is already running")
        self._server = await asyncio.start_server(
            self._accept,
            self._host,
            self._port,
            limit=self._buffer_size,
            ssl=self._listening_context,
            ssl_handshake_timeout=None if self._listening_context is None else _HANDSHAKE_TIMEOUT,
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

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Handle one connection. It is closed when this returns."""
        raise NotImplementedError

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._server is None or not self._server.is_serving():
            # The TLS handshake ended after close() had cancelled the other connections
            writer.transport.abort()
            return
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
            await self.serve(reader, writer)
            writer.close()
            await writer.wait_closed()
        except OSError as error:
            _logger.info("Lost the connection to a client: %s", error)
