"""Receives the events of other devices (LXI Event Messaging Extended Function 1.1, 3.3)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection, Coroutine, Sequence
from copy import replace
from typing import Any, NamedTuple, override

from .._server import StreamServer
from ..clock import Clock, wait_until
from ..event_log import EventLog
from ._multicast import find_interfaces, open_receivers
from .message import HEADER_SIZE, MAX_NAME_LENGTH, DataKind, EventMessage
from .sender import EventSender

_logger = logging.getLogger(__name__)

DEFAULT_PORT = 5044

_MAX_CONNECTIONS = 64
_MAX_MESSAGE_SIZE = 1 << 20
_MAX_WAITING = 1000

type EventHandler = Callable[[EventMessage], Awaitable[None]]


class _Response(NamedTuple):
    handler: EventHandler
    delay: int
    ignores_late: bool


class EventReceiver:
    """Calls a function when an event arrives, over UDP or TCP.

    The messages are neither encrypted nor protected with a login. While a device responds to
    them, it is in the unsecure mode of LXI Security.
    """

    def __init__(
        self,
        interfaces: Sequence[str] | None = None,
        port: int = DEFAULT_PORT,
        *,
        domain: int = 0,
        clock: Clock | None = None,
        log: EventLog | None = None,
        sender: EventSender | None = None,
        data_kinds: Collection[int] = (),
    ) -> None:
        """The interfaces are addresses of this device, by default all. Link-local addresses of IPv6
        need the interface too, such as "fe80::1%eth0".

        Only messages of the same domain matter. LXI requires that users can change it, so the
        attribute domain can be set at any time.

        The clock is the one of IEEE 1588. Without it, the device can't know when the time of a
        message is, and responds at once. All messages are written to the log.

        The sender is the one of the same device. Its own events don't come back to it over
        multicast.

        LXI wants devices to ignore messages with data that they don't know. The data kinds are the
        numbers from 0 to 127 that the device knows.
        """
        self.domain = domain
        self._interfaces = interfaces
        self._clock = clock
        self._log = log
        self._sender = sender
        self._data_kinds = {*DataKind, *data_kinds}
        self._responses: dict[str, _Response] = {}
        self._states: dict[str, bool] = {}
        self._server = _TcpServer(interfaces, port, self._receive)
        self._transports: list[asyncio.DatagramTransport] = []
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def port(self) -> int:
        """The port that the receiver listens on."""
        return self._server.port

    def on(
        self, name: str, handler: EventHandler, *, delay: int = 0, ignores_late: bool = False
    ) -> None:
        """Call the coroutine function for each event with this name. It replaces an older one.

        It gets the message, with the time of the event. The delay is in nanoseconds, and is added
        to this time. It can be negative. If the result is in the past, the function is called at
        once, or never if ignores_late is True.

        If a signal turns on twice without turning off, the function is first called for the event
        that is missing in between, as LXI requires.
        """
        self._responses[name[:MAX_NAME_LENGTH]] = _Response(handler, delay, ignores_late)

    def remove(self, name: str) -> None:
        """Ignore the events with this name again, as at the start."""
        self._responses.pop(name[:MAX_NAME_LENGTH], None)
        self._states.pop(name[:MAX_NAME_LENGTH], None)

    async def start(self) -> None:
        """Start to listen. Raises an OSError if the port is in use.

        If the device gets other network interfaces, close the receiver and start it again.
        """
        await self._server.start()
        loop = asyncio.get_running_loop()
        try:
            for sock in open_receivers(find_interfaces(self._interfaces), self.port):
                transport, _ = await loop.create_datagram_endpoint(
                    lambda: _UdpReceiver(self._receive_packet), sock=sock
                )
                self._transports.append(transport)
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        """Stop to listen, and forget the events that are still waiting for their time."""
        for transport in self._transports:
            transport.abort()
        self._transports.clear()
        await self._server.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def _receive_packet(self, message: EventMessage, address: tuple[str, int]) -> None:
        if self._sender is None or not self._sender.is_own(address):
            self._receive(message, f"{address[0]} (UDP)")

    def _receive(self, message: EventMessage, origin: str) -> None:
        if message.domain != self.domain:
            return
        if self._log is not None:
            self._log.add(f"Received {message} from {origin}")
        response = self._responses.get(message.name)
        if (
            response is None
            or message.is_error
            or message.is_acknowledgement
            or any(field.kind not in self._data_kinds for field in message.data)
        ):
            return
        if len(self._tasks) >= _MAX_WAITING:
            _logger.warning("Too many events are waiting, so %s is ignored", message)
            return
        if self._clock is not None and message.time is None:
            message = replace(message, time=self._clock())
        messages = [message]
        if not message.is_stateless:
            if self._states.get(message.name) == message.is_true:
                messages.insert(0, replace(message, is_true=not message.is_true, data=()))
            self._states[message.name] = message.is_true
        self._start(self._respond(response, messages))

    def _start(self, coroutine: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _respond(self, response: _Response, messages: Sequence[EventMessage]) -> None:
        time = messages[0].time
        if self._clock is not None and time is not None:
            if response.ignores_late and time + response.delay < self._clock():
                return
            await wait_until(self._clock, time + response.delay)
        elif response.delay > 0:
            await asyncio.sleep(response.delay / 1e9)
        for message in messages:
            try:
                await response.handler(message)
            except Exception:
                _logger.exception("The response to the event %s failed", message)


class _UdpReceiver(asyncio.DatagramProtocol):
    def __init__(self, receive: Callable[[EventMessage, tuple[str, int]], None]) -> None:
        self._receive = receive

    @override
    def datagram_received(self, data: bytes, addr: tuple[str | Any, int]) -> None:
        try:
            message = EventMessage.from_bytes(data)
        except ValueError as error:
            _logger.info("Ignored a packet from %s: %s", addr[0], error)
            return
        self._receive(message, addr[:2])


class _TcpServer(StreamServer):
    def __init__(
        self,
        host: Sequence[str] | None,
        port: int,
        receive: Callable[[EventMessage, str], None],
    ) -> None:
        super().__init__(host, port)
        self._receive = receive

    @override
    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if len(self._connections) > _MAX_CONNECTIONS:
            _logger.warning("Refused a connection, because there are too many")
            return
        origin = f"{writer.get_extra_info('peername')[0]} (TCP)"
        try:
            while True:
                self._receive(await _read_message(reader), origin)
        except asyncio.IncompleteReadError:
            return
        except ValueError as error:
            # Nobody knows where the next message starts
            _logger.info("Closed the connection from %s: %s", origin, error)


async def _read_message(reader: asyncio.StreamReader) -> EventMessage:
    message = await reader.readexactly(HEADER_SIZE)
    # Finds out early that this is something else
    EventMessage.from_bytes(message)
    while (length := await reader.readexactly(2)) != b"\0\0":
        message += length + await reader.readexactly(1 + int.from_bytes(length))
        if len(message) > _MAX_MESSAGE_SIZE:
            raise ValueError("The message is too long")
    return EventMessage.from_bytes(message)
