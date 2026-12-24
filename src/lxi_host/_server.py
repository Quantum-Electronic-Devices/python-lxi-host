"""What the TCP servers of this library have in common."""

import asyncio
import logging
import socket
import ssl
from collections.abc import Awaitable, Callable, Sequence

_logger = logging.getLogger(__name__)

# A client that does not start the TLS handshake can't stay for long
_HANDSHAKE_TIMEOUT = 5
_PORT_ATTEMPTS = 20

type Host = str | Sequence[str] | None
"""One or several addresses of the computer, or None for all."""


async def listen_on_one_port(
    bind: Callable[[int], Awaitable[asyncio.Server]], port: int
) -> asyncio.Server:
    """Call the function with a port that is free on all addresses, if the port is 0."""
    server = await bind(port)
    for _ in range(_PORT_ATTEMPTS):
        ports = {sock.getsockname()[1] for sock in server.sockets}
        if len(ports) == 1:
            return server
        # The system has picked a free port for each address, but clients only know one
        server.close()
        await server.wait_closed()
        try:
            server = await bind(ports.pop())
        except OSError:
            # Another program uses it on one of the addresses
            server = await bind(0)
    server.close()
    raise OSError("There is no port that is free on all addresses")


class StreamServer:
    """A TCP server. A subclass handles a connection in serve()."""

    def __init__(
        self,
        host: Host,
        port: int,
        *,
        buffer_size: int = 65536,
        max_connections: int | None = None,
    ) -> None:
        """Without a host, the server listens on all interfaces. Port 0 picks a free port.

        If there are more than max_connections, the new ones are closed at once.
        """
        self._host = host
        self._port = port
        self._buffer_size = buffer_size
        self._max_connections = max_connections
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
        server = await listen_on_one_port(self._bind, self._port)
        self._server = server
        await server.start_serving()

    async def _bind(self, port: int) -> asyncio.Server:
        return await asyncio.start_server(
            self._accept,
            self._host,
            port,
            limit=self._buffer_size,
            ssl=self._listening_context,
            ssl_handshake_timeout=None if self._listening_context is None else _HANDSHAKE_TIMEOUT,
            start_serving=False,
        )

    async def close(self) -> None:
        """Stop to listen and end all connections. Commands that are still running are cancelled."""
        if self._server is None:
            return
        self._server.close()
        # Also those that have not finished the TLS handshake
        self._server.abort_clients()
        for connection in self._connections:
            connection.cancel()
        await asyncio.gather(*self._connections, return_exceptions=True)
        await self._server.wait_closed()
        self._server = None

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Handle one connection. It is closed when this returns."""
        raise NotImplementedError

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Not a coroutine function, so that close() knows every connection from the start
        if self._max_connections is not None and len(self._connections) >= self._max_connections:
            _logger.warning(
                "Refused a connection, because there are already %s", self._max_connections
            )
            writer.close()
            return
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
