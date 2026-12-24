"""The connection from the server back to the client that tells about service requests."""

import asyncio
import itertools

from .link import DeviceError, ErrorCode
from .rpc import Arguments, pack_call, pack_opaque, pack_record

_SERVICE_REQUEST = 30
_TCP = 0
_CONNECT_TIMEOUT = 2
_MAX_PORT = 0xFFFF


class InterruptChannel:
    """Calls a small server that is a part of the client."""

    def __init__(self, writer: asyncio.StreamWriter, program: int, version: int) -> None:
        self._writer = writer
        self._program = program
        self._version = version
        self._ids = itertools.count(1)

    @classmethod
    async def open(cls, host: str, arguments: Arguments) -> "InterruptChannel":
        """Connect to the client as it wishes.

        The client also names an address. It is ignored in favour of the host that the client really
        has, so that nobody can make the server connect to other computers.
        """
        _, port, program, version, family = (arguments.unsigned() for _ in range(5))
        if family != _TCP:
            raise DeviceError(ErrorCode.NOT_SUPPORTED)
        if port > _MAX_PORT:
            # Windows would connect to another port instead of reporting an error
            raise DeviceError(ErrorCode.NO_CHANNEL)
        try:
            async with asyncio.timeout(_CONNECT_TIMEOUT):
                _, writer = await asyncio.open_connection(host, port)
        except OSError:
            raise DeviceError(ErrorCode.NO_CHANNEL) from None
        return cls(writer, program, version)

    def request_service(self, handle: bytes) -> None:
        """Tell the client to look at the status byte. The handle tells it which link it is."""
        if self._writer.is_closing():
            return
        call_id = next(self._ids) & 0xFFFFFFFF
        call = pack_call(call_id, self._program, self._version, _SERVICE_REQUEST)
        self._writer.write(pack_record(call + pack_opaque(handle)))

    def close(self) -> None:
        self._writer.close()
