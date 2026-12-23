"""SCPI over a raw TCP connection: each line is a message, and each answer is a line."""

import asyncio
from typing import override

from .._server import StreamServer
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
    ) -> None:
        """Without a host, the server listens on all interfaces. Port 0 picks a free port."""
        super().__init__(host, port, buffer_size=max_message_length)
        self._instrument = instrument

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
