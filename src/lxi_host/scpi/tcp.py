"""SCPI over a raw TCP connection: each line is a message, and each answer is a line."""

import asyncio
import ssl
from pathlib import Path
from typing import override

from .._server import Host, StreamServer
from .._tls import ReplaceableContext, create_ssl_context
from ..client_certificates import ClientCertificates
from .errors import ScpiError
from .instrument import Instrument
from .parser import find_line
from .session import Session

DEFAULT_PORT = 5025
_CHUNK_SIZE = 65536


class TcpServer(StreamServer):
    """Lets clients send commands to an instrument over TCP.

    Only clients with a certificate can log in. For all others, context.user is None. Each
    connection is a Session of its own and runs its messages one after the other.
    """

    def __init__(
        self,
        instrument: Instrument,
        host: Host = None,
        port: int = DEFAULT_PORT,
        *,
        max_message_length: int = 65536,
        max_clients: int = 64,
        certificate: Path | None = None,
        key: Path | None = None,
        client_certificates: ClientCertificates | None = None,
        require_login: bool = False,
    ) -> None:
        """The host can be several addresses. Without one, the server listens on all interfaces.
        Port 0 picks a free port. If there are too many clients, the connections of new ones are
        closed at once.

        With a certificate and its private key, which are PEM files, all connections are encrypted
        with TLS. Clients that don't use it can't connect.

        With client certificates, clients can log in with a certificate of their own. If the login
        is required, the others can't do anything.
        """
        super().__init__(host, port, buffer_size=max_message_length, max_connections=max_clients)
        if (certificate is None) != (key is None):
            raise ValueError("The certificate and its key belong together")
        if client_certificates is not None and certificate is None:
            raise ValueError("A login needs encryption, and with it a certificate")
        if require_login and client_certificates is None:
            raise ValueError("A login needs client certificates")
        self._instrument = instrument
        self._max_message_length = max_message_length
        self._certificate = certificate
        self._key = key
        self._client_certificates = client_certificates
        self._requires_login = require_login
        self._tls: ReplaceableContext | None = None

    @override
    async def start(self) -> None:
        """Start to listen. Raises an OSError if the port is in use or a file can't be read."""
        if self._certificate is not None and self._key is not None:
            self._tls = ReplaceableContext(self._create_context(self._certificate, self._key))
            self._listening_context = self._tls.listening
        await super().start()

    def reload_certificate(self) -> None:
        """Read all certificate files again, and use them for new connections.

        Raises an OSError if this is not possible. Then the server keeps the old certificate.
        """
        if self._certificate is None or self._key is None:
            raise RuntimeError("The server has no certificate")
        context = self._create_context(self._certificate, self._key)
        # start() reads the files anyway
        if self._tls is not None:
            self._tls.replace(context)

    def _create_context(self, certificate: Path, key: Path) -> ssl.SSLContext:
        context = create_ssl_context(certificate, key)
        if self._client_certificates is not None:
            self._client_certificates.add_to(context, are_required=self._requires_login)
        return context

    @override
    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        user = None
        if self._client_certificates is not None:
            user = await self._client_certificates.identify(writer.get_extra_info("ssl_object"))
            if user is None and self._requires_login:
                return
        session = Session(self._instrument, user)
        try:
            await self._run_messages(session, reader, writer)
        except asyncio.IncompleteReadError:
            # The client closed the connection. A last message without a newline may have been cut
            # off, so it is not run.
            pass
        finally:
            session.close()

    async def _run_messages(
        self, session: Session, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        while True:
            message = await self._read_message(reader)
            if message is None:
                session.errors.push(ScpiError(-363))
                continue
            answer = await session.execute(message)
            if answer is not None:
                writer.write(answer.encode("latin-1") + b"\n")
                await writer.drain()

    async def _read_message(self, reader: asyncio.StreamReader) -> str | None:
        """Return the next message, or None if it was too long. In that case all of it is skipped.

        A newline ends the message, unless it is in a block of binary data.
        """
        text = ""
        end = 0
        is_too_long = False
        while True:
            try:
                line = await reader.readuntil(b"\n")
            except asyncio.LimitOverrunError as error:
                await reader.readexactly(error.consumed)
                is_too_long = True
                continue
            if is_too_long:
                return None
            text += line.decode("latin-1")
            message_end, end = find_line(text, end)
            if end == len(text):
                return text[:message_end] if message_end <= self._max_message_length else None
            if end > self._max_message_length:
                is_too_long = True
                await _skip(reader, end - len(text))
            else:
                text += (await reader.readexactly(end - len(text))).decode("latin-1")


async def _skip(reader: asyncio.StreamReader, count: int) -> None:
    while count > 0:
        count -= len(await reader.readexactly(min(count, _CHUNK_SIZE)))
