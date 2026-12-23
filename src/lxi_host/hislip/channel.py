"""A connection that can switch its encryption on and off while it is open."""

import asyncio
import contextlib
import ssl
from collections.abc import Callable
from functools import partial

_CHUNK_SIZE = 65536
_TLS_TIMEOUT = 10


class Channel:
    """The server side of one TCP connection.

    asyncio can only switch TLS on, and closes the connection at its end. HiSLIP continues without
    encryption after it, so this class runs TLS by itself between the client and the messages.
    """

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        self._incoming = ssl.MemoryBIO()
        self._outgoing = ssl.MemoryBIO()
        self._tls: ssl.SSLObject | None = None
        # Messages that wait until the switch is complete. None if there is no switch.
        self._held: list[bytes] | None = None
        # What the client has sent directly after the end of the encryption
        self._rest = b""

    @property
    def is_encrypted(self) -> bool:
        """True once TLS is established, until its end."""
        return self._tls is not None and self._held is None

    @property
    def tls_unique(self) -> bytes | None:
        """What only the two ends of this TLS connection know (RFC 5929). TLS 1.3 has none."""
        if self._tls is None or self._tls.version() == "TLSv1.3":
            return None
        return self._tls.get_channel_binding("tls-unique")

    @property
    def tls(self) -> ssl.SSLObject | None:
        """The TLS connection, or None if there is none."""
        return self._tls

    async def start_tls(self, context: ssl.SSLContext) -> None:
        """Encrypt everything from now on. Raises an OSError if this fails."""
        self._held = []
        self._incoming, self._outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        self._tls = context.wrap_bio(self._incoming, self._outgoing, server_side=True)
        async with asyncio.timeout(_TLS_TIMEOUT):
            await self._run_tls(self._tls.do_handshake)
        self._release()

    async def end_tls(self) -> None:
        """Continue without encryption, once the client has ended it too."""
        assert self._tls is not None
        self._held = []
        async with asyncio.timeout(_TLS_TIMEOUT):
            await self._run_tls(self._tls.unwrap)
        self._tls = None
        self._rest = self._incoming.read()
        self._release()

    async def readexactly(self, n: int) -> bytes:
        """The same as in asyncio.StreamReader."""
        data = bytearray()
        if self._tls is None:
            data += self._rest[:n]
            self._rest = self._rest[n:]
            try:
                return bytes(data + await self._reader.readexactly(n - len(data)))
            except asyncio.IncompleteReadError as error:
                raise asyncio.IncompleteReadError(bytes(data + error.partial), n) from None
        while len(data) < n:
            try:
                part = await self._run_tls(partial(self._tls.read, n - len(data)))
            except ssl.SSLEOFError:
                # Many clients close the connection without ending TLS first
                part = b""
            if not part:
                raise asyncio.IncompleteReadError(bytes(data), n)
            data += part
        return bytes(data)

    def write(self, data: bytes) -> None:
        """The same as in asyncio.StreamWriter. Can raise an OSError if TLS has failed."""
        if self._held is not None:
            self._held.append(data)
        elif self._tls is None:
            self._writer.write(data)
        else:
            view = memoryview(data)
            while view:
                view = view[self._tls.write(view) :]
            self._flush()

    async def drain(self) -> None:
        """The same as in asyncio.StreamWriter."""
        await self._writer.drain()

    def is_closing(self) -> bool:
        """True if the connection is closed or about to be closed."""
        return self._writer.is_closing()

    def close(self) -> None:
        """Send what is left, and then close the connection."""
        if self._tls is not None:
            # Tell the client that this is the end, but do not wait for its answer
            with contextlib.suppress(ssl.SSLError):
                self._tls.unwrap()
            self._flush()
        self._writer.close()

    def abort(self) -> None:
        """Close the connection at once."""
        self._writer.transport.abort()

    async def _run_tls[T](self, step: Callable[[], T]) -> T:
        """Repeat a step of TLS with more data from the client until it is complete."""
        while True:
            try:
                return step()
            except ssl.SSLWantReadError:
                pass
            finally:
                # Also after an error, because it tells the client the reason
                self._flush()
            data = await self._reader.read(_CHUNK_SIZE)
            if data:
                self._incoming.write(data)
            else:
                self._incoming.write_eof()

    def _flush(self) -> None:
        data = self._outgoing.read()
        if data:
            self._writer.write(data)

    def _release(self) -> None:
        held, self._held = self._held or [], None
        for data in held:
            self.write(data)
