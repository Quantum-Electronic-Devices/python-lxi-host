"""An HTTPS server that runs inside the program. It needs the extra "web", which is uvicorn."""

import asyncio
import contextlib
import socket
import ssl
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import uvicorn

DEFAULT_PORT = 443
_CLOSE_TIMEOUT = 5


class WebServer:
    """Serves an ASGI application, such as a WebApp, with HTTPS.

    It runs in the event loop of the caller, next to the other servers of the library.
    """

    def __init__(
        self,
        app: Callable[..., Any],
        certificate: Path,
        key: Path,
        host: str | None = None,
        port: int = DEFAULT_PORT,
    ) -> None:
        """The certificate and its private key are PEM files.

        Without a host, the server listens on all interfaces. Port 0 picks a free port.
        """
        self._app = app
        self._certificate = certificate
        self._key = key
        self._host = host
        self._port = port
        self._sockets: list[socket.socket] = []
        self._server: _Server | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def port(self) -> int:
        """The port that the server listens on."""
        return self._sockets[0].getsockname()[1] if self._sockets else self._port

    async def start(self) -> None:
        """Start to listen.

        Raises an OSError if the port is in use or not permitted, or a file can't be read.
        """
        if self._task is not None:
            raise RuntimeError("The server is already running")
        config = uvicorn.Config(
            self._app,
            ssl_context_factory=lambda config, default: self._create_ssl_context(),
            # The program decides about its logs
            log_config=None,
            access_log=False,
            # Nobody else may say where a request comes from
            proxy_headers=False,
            server_header=False,
            timeout_graceful_shutdown=_CLOSE_TIMEOUT,
        )
        config.load()
        self._sockets = await self._listen()
        self._server = _Server(config)
        self._task = asyncio.create_task(self._server.run_until_closed(self._sockets))
        await self._server.is_decided.wait()
        if not self._server.started:
            try:
                await self._task
            finally:
                self._forget()

    async def close(self) -> None:
        """Stop to listen, finish the requests that are running and end all connections."""
        if self._task is None or self._server is None:
            return
        self._server.should_exit = True
        try:
            await self._task
        finally:
            self._forget()

    def _forget(self) -> None:
        for sock in self._sockets:
            sock.close()
        self._sockets = []
        self._server = None
        self._task = None

    def _create_ssl_context(self) -> ssl.SSLContext:
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        # LXI Device Specification 1.6.2, chapter 9.1
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(self._certificate, self._key)
        return context

    async def _listen(self) -> list[socket.socket]:
        """Open the port here, because uvicorn would end the program if it is in use."""
        listener = await asyncio.get_running_loop().create_server(
            asyncio.Protocol, self._host, self._port, start_serving=False
        )
        try:
            return [socket.fromfd(s.fileno(), s.family, s.type) for s in listener.sockets]
        finally:
            listener.close()


class _Server(uvicorn.Server):
    """A uvicorn server that is a part of a program, instead of the program itself."""

    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.is_decided = asyncio.Event()
        """Set once the server has started, or can't start."""

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        self.is_decided.set()

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        """Leave signals such as Ctrl+C to the program."""
        yield

    async def run_until_closed(self, sockets: list[socket.socket]) -> None:
        try:
            await self.serve(sockets)
        except SystemExit as error:
            raise RuntimeError("The web application could not start") from error
        finally:
            self.is_decided.set()
