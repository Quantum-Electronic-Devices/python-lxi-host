"""SCPI over a raw TCP connection: each line is a message, and each answer is a line."""

import asyncio
from pathlib import Path
from typing import override

from .._server import StreamServer
from .._tls import ReplaceableContext, create_ssl_context
from .errors import ScpiError
from .instrument import Instrument
from .session import Session

DEFAULT_PORT = 5025


class TcpServer(StreamServer):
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
        certificate: Path | None = None,
        key: Path | None = None,
    ) -> None:
        """Without a host, the server listens on all interfaces. Port 0 picks a free port.

        With a certificate and its private key, which are PEM files, all connections are encrypted
        with TLS. Clients that don't use it can't connect.
        """
        super().__init__(host, port, buffer_size=max_message_length)
        if (certificate is None) != (key is None):
            raise ValueError("The certificate and its key belong together")
        self._instrument = instrument
        self._certificate = certificate
        self._key = key
        self._tls: ReplaceableContext | None = None

    @override
    async def start(self) -> None:
        """Start to listen. Raises an OSError if the port is in use or a file can't be read."""
        if self._certificate is not None and self._key is not None:
            self._tls = ReplaceableContext(create_ssl_context(self._certificate, self._key))
            self._listening_context = self._tls.listening
        await super().start()

    def reload_certificate(self) -> None:
        """Read the two files again, and use them for new connections.

        Raises an OSError if this is not possible. Then the server keeps the old certificate.
        """
        if self._certificate is None or self._key is None:
            raise RuntimeError("The server has no certificate")
        context = create_ssl_context(self._certificate, self._key)
        # start() reads the files anyway
        if self._tls is not None:
            self._tls.replace(context)

    @override
    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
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
