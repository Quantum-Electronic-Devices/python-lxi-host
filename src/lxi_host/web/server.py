"""An HTTPS server that runs inside the program. It needs the extra "web", which is uvicorn."""

import asyncio
import contextlib
import re
import socket
import ssl
from collections.abc import Awaitable, Callable, Generator
from pathlib import Path
from typing import Literal, Never, cast, override

import uvicorn

from .._server import Host, listen_on_one_port
from .._tls import ReplaceableContext, create_ssl_context
from .app import Send, get_host
from .forms import Message, Receive, Scope

# Frameworks have different types for the parameters of an application, and Never fits to all
type Application = Callable[[Never, Never, Never], Awaitable[object]]

DEFAULT_PORT = 443
DEFAULT_REDIRECT_PORT = 80
_CLOSE_TIMEOUT = 5
_PORT = re.compile(r":\d+$", re.ASCII)


class WebServer:
    """Serves an ASGI application, such as a WebApp, with HTTPS.

    It runs in the event loop of the caller, next to the other servers of the library.
    """

    def __init__(
        self,
        app: Application,
        certificate: Path,
        key: Path,
        host: Host = None,
        port: int = DEFAULT_PORT,
        *,
        redirect_port: int | None = DEFAULT_REDIRECT_PORT,
        http2: bool = False,
    ) -> None:
        """The certificate and its private key are PEM files.

        The host can be several addresses. Without one, the server listens on all interfaces.
        Port 0 picks a free port. Clients that use HTTP on the redirect port are sent to HTTPS. None
        turns this off.

        HTTP/2 needs the extra "http2", which is zttp. Its authors call it experimental and not
        ready for production. It then also handles the clients that use HTTP/1.1.
        """
        self._app = app
        self._certificate = certificate
        self._key = key
        self._host = host
        self._port = port
        self._redirect_port = redirect_port
        self._http2 = http2
        self._tls: ReplaceableContext | None = None
        self._server: _Server | None = None
        self._redirect_server: _Server | None = None

    @property
    def port(self) -> int:
        """The port that the server listens on."""
        return self._port if self._server is None else self._server.port

    @property
    def redirect_port(self) -> int | None:
        """The port that sends clients to HTTPS, or None."""
        return self._redirect_port if self._redirect_server is None else self._redirect_server.port

    async def start(self) -> None:
        """Start to listen.

        Raises an OSError if a port is in use or not permitted, or a file can't be read.
        """
        if self._server is not None:
            raise RuntimeError("The server is already running")
        self._tls = ReplaceableContext(self._create_ssl_context())
        config = _config(self._app, "zttp" if self._http2 else "h11", self._tls.listening)
        config.load()
        try:
            self._server = _Server(config, await _listen(self._host, self._port))
            if self._redirect_port is not None:
                sockets = await _listen(self._host, self._redirect_port)
                self._redirect_server = _Server(_config(self._redirect, "h11"), sockets)
                await self._redirect_server.start()
            await self._server.start()
        except BaseException:
            await self.close()
            raise

    def reload_certificate(self) -> None:
        """Read the two files again, and use them for new connections.

        Raises an OSError if this is not possible. Then the server keeps the old certificate.
        """
        context = self._create_ssl_context()
        # start() reads the files anyway
        if self._tls is not None:
            self._tls.replace(context)

    async def close(self) -> None:
        """Stop to listen, finish the requests that are running and end all connections."""
        servers = [server for server in (self._redirect_server, self._server) if server]
        self._redirect_server = self._server = None
        await asyncio.gather(*(server.close() for server in servers))

    async def _redirect(self, scope: Message, receive: Receive, send: Send) -> None:
        """Send a client from HTTP to the same address with HTTPS."""
        request = cast(Scope, scope)
        host = get_host(request)
        headers = [(b"content-length", b"0")]
        if host is not None:
            port = "" if self.port == DEFAULT_PORT else f":{self.port}"
            url = f"https://{_PORT.sub('', host)}{port}".encode("ascii") + request["raw_path"]
            if request["query_string"]:
                url += b"?" + request["query_string"]
            headers.append((b"location", url))
        # Not a permanent redirect, because browsers would remember it even if HTTPS is given up
        status = 400 if host is None else 307
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body"})

    def _create_ssl_context(self) -> ssl.SSLContext:
        context = create_ssl_context(self._certificate, self._key)
        context.set_alpn_protocols(["h2", "http/1.1"] if self._http2 else ["http/1.1"])
        return context


def _config(
    app: Application,
    http: Literal["h11", "zttp"],
    context: ssl.SSLContext | None = None,
) -> uvicorn.Config:
    return uvicorn.Config(
        app,
        interface="asgi3",
        # The program decides about its logs
        log_config=None,
        access_log=False,
        # Nobody else may say where a request comes from
        proxy_headers=False,
        server_header=False,
        timeout_graceful_shutdown=_CLOSE_TIMEOUT,
        http=http,
        http2=http == "zttp",
        ssl_context_factory=None if context is None else lambda *_: context,
    )


async def _listen(host: Host, port: int) -> list[socket.socket]:
    """Open the port here, because uvicorn would end the program if it is in use."""
    create_server = asyncio.get_running_loop().create_server
    listener = await listen_on_one_port(
        lambda port: create_server(asyncio.Protocol, host, port, start_serving=False), port
    )
    try:
        return [socket.fromfd(s.fileno(), s.family, s.type) for s in listener.sockets]
    finally:
        listener.close()


class _Server(uvicorn.Server):
    """A uvicorn server that is a part of a program, instead of the program itself."""

    def __init__(self, config: uvicorn.Config, sockets: list[socket.socket]) -> None:
        super().__init__(config)
        self.port: int = sockets[0].getsockname()[1]
        self._sockets = sockets
        self._task: asyncio.Task[None] | None = None
        # Set once the server has started, or can't start
        self._is_decided = asyncio.Event()

    @override
    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        """Leave signals such as Ctrl+C to the program."""
        yield

    @override
    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        self._is_decided.set()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run())
        await self._is_decided.wait()
        if not self.started:
            task, self._task = self._task, None
            await task

    async def close(self) -> None:
        self.should_exit = True
        if self._task is not None:
            await self._task
        for sock in self._sockets:
            sock.close()

    async def _run(self) -> None:
        try:
            await self.serve(self._sockets)
        except SystemExit as error:
            raise RuntimeError("The web application could not start") from error
        finally:
            self._is_decided.set()
