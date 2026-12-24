"""Tells other devices about events (LXI Event Messaging Extended Function 1.1, chapter 3)."""

import asyncio
import contextlib
import logging
import socket
from collections.abc import Sequence
from copy import replace
from typing import NamedTuple

from ..clock import Clock
from ..event_log import EventLog
from ..trigger_bus import CHANNELS, TriggerBus
from ._multicast import GROUP_IPV4, GROUP_IPV6, Interface, find_interfaces, open_sender
from .destinations import Destination, parse_destinations
from .message import MAX_NAME_LENGTH, DataField, EventMessage

_logger = logging.getLogger(__name__)

# What fits into a packet of Ethernet with IPv6. LXI does not allow more over UDP.
_MAX_UDP_SIZE = 1452
_MAX_UNSENT_BYTES = 1 << 20
_CONNECT_TIMEOUT = 10
_RETRY_DELAYS = (1, 2, 5, 10, 30)

# LXI defines these. All others are stateless.
_SIGNALS = {
    *(f"LAN{number}" for number in range(8)),
    "OperationComplete"[:MAX_NAME_LENGTH],
    "Measuring",
    "Settling",
    "Sweeping",
    "WaitingForArm",
    "WaitingForTrigger"[:MAX_NAME_LENGTH],
}

_CHANNELS = {f"LXI{channel}": channel for channel in range(CHANNELS)}


class _Output(NamedTuple):
    destinations: list[Destination]
    only_state: bool | None


class EventSender:
    """Sends events to all devices over UDP multicast, or to some of them over TCP.

    The connections stay open, so that an event does not have to wait for one. If a device can't
    be reached, it does not get the event, and the sender tries to connect to it again.
    """

    def __init__(
        self,
        interfaces: Sequence[str] | None = None,
        *,
        domain: int = 0,
        clock: Clock | None = None,
        log: EventLog | None = None,
        trigger_bus: TriggerBus | None = None,
    ) -> None:
        """The arguments are the same as those of the EventReceiver.

        Without a clock, the messages don't tell when the event happened. With a trigger bus, events
        can also go to its channels.
        """
        self.domain = domain
        self._interfaces = interfaces
        self._clock = clock
        self._log = log
        self._trigger_bus = trigger_bus
        self._outputs: dict[str, _Output] = {}
        self._sockets: list[_MulticastSocket] = []
        self._connections: dict[tuple[str, int], _Connection] = {}
        self._is_running = False

    def set_output(
        self, name: str, destinations: str = "ALL", *, only_state: bool | None = None
    ) -> None:
        """Set who gets the event. LXI requires that users can choose this.

        The destinations are separated by commas. "ALL" stands for all devices, and
        "192.168.1.2:5044/LAN1" sends the event to a single one, as LAN1. The port and the name
        are optional. "/LXI0" to "/LXI7" are the channels of the trigger bus. Raises a ValueError if
        a destination is not valid.

        If several devices send the same event, choose the state that matters as only_state, so
        that their signals don't mix. LXI calls this Wired-OR. It doesn't change the trigger bus.
        """
        parsed = parse_destinations(destinations)
        for destination in parsed:
            if destination.host is None and (
                self._trigger_bus is None or destination.name not in _CHANNELS
            ):
                raise ValueError(f"The device has no output /{destination.name}")
        self._outputs[name] = _Output(parsed, only_state)
        self._update_connections()

    def remove_output(self, name: str) -> None:
        """Don't send this event any more, as at the start."""
        self._outputs.pop(name, None)
        self._update_connections()

    async def start(self) -> None:
        """Open the connections in the background.

        If the device gets other network interfaces, close the sender and start it again.
        """
        self._sockets = [
            _MulticastSocket(interface, sock)
            for interface, sock in open_sender(find_interfaces(self._interfaces))
        ]
        self._is_running = True
        self._update_connections()

    async def close(self) -> None:
        self._is_running = False
        for sock in self._sockets:
            sock.close()
        self._sockets.clear()
        connections = list(self._connections.values())
        self._connections.clear()
        await asyncio.gather(*(connection.close() for connection in connections))

    def is_own(self, address: tuple[str, int]) -> bool:
        """True if a packet comes from this sender. Computers get their own multicast messages."""
        return any(sock.address == address for sock in self._sockets)

    def send(
        self,
        name: str,
        is_true: bool = True,
        *,
        time: int | None = None,
        data: Sequence[DataField] = (),
    ) -> None:
        """Tell the devices that the event has just happened, or when it will.

        The trigger bus has no times, so its channels change at once.

        It does nothing if the event has no output. For LAN0 to LAN7 and the other signals of LXI,
        also call it with False when the signal is off again. Raises a ValueError if the data is
        too long for a packet.
        """
        output = self._outputs.get(name)
        if output is None:
            return
        only_state = output.only_state
        remote = [
            destination
            for destination in output.destinations
            if destination.host is not None and only_state in (None, is_true)
        ]
        if time is None and self._clock is not None:
            time = self._clock()
        event = EventMessage(name, is_true, time=time, data=data, domain=self.domain)
        messages = []
        for destination in remote:
            sent_name = (destination.name or name)[:MAX_NAME_LENGTH]
            is_stateless = sent_name not in _SIGNALS
            message = replace(event, name=sent_name, is_stateless=is_stateless)
            if destination.is_multicast and len(message.to_bytes()) > _MAX_UDP_SIZE:
                raise ValueError("The event does not fit into a packet")
            messages.append((destination, message))
        for destination in output.destinations:
            if self._trigger_bus is not None and destination.host is None:
                self._trigger_bus.send(_CHANNELS[destination.name or ""], is_true)
        for destination, message in messages:
            self._send_to(destination, message)

    def _send_to(self, destination: Destination, message: EventMessage) -> None:
        if destination.is_multicast:
            is_sent = [sock.send(message, destination.port) for sock in self._sockets]
            is_successful = any(is_sent)
        else:
            connection = self._connections.get(_key(destination))
            is_successful = connection is not None and connection.send(message)
        action = "Sent" if is_successful else "Could not send"
        if not is_successful:
            _logger.warning("Could not send the event %s to %s", message, destination.host)
        if self._log is not None:
            self._log.add(f"{action} {message} to {destination.host}")

    def _update_connections(self) -> None:
        if not self._is_running:
            return
        wanted = {
            _key(destination)
            for output in self._outputs.values()
            for destination in output.destinations
            if destination.host is not None and not destination.is_multicast
        }
        for key in self._connections.keys() - wanted:
            self._connections.pop(key).cancel()
        for key in wanted - self._connections.keys():
            self._connections[key] = _Connection(*key)


def _key(destination: Destination) -> tuple[str, int]:
    return destination.host or "", destination.port


class _MulticastSocket:
    def __init__(self, interface: Interface, sock: socket.socket) -> None:
        self._interface = interface
        self._sock = sock
        self._sequences: dict[int, int] = {}
        self.address: tuple[str, int] = sock.getsockname()[:2]

    def send(self, message: EventMessage, port: int) -> bool:
        sequence = self._sequences.get(port, 0)
        self._sequences[port] = sequence + 1
        packet = replace(message, sequence=sequence).to_bytes()
        address = (
            (GROUP_IPV6, port, 0, self._interface.scope)
            if self._interface.is_ipv6
            else (GROUP_IPV4, port)
        )
        try:
            self._sock.sendto(packet, address)
        except OSError as error:
            _logger.info("No event over multicast on %s: %s", self._interface.address, error)
            return False
        return True

    def close(self) -> None:
        self._sock.close()


class _Connection:
    """Connects to a device again and again, until it is closed."""

    def __init__(self, host: str, port: int) -> None:
        self._host = host
        self._port = port
        self._sequence = 0
        self._writer: asyncio.StreamWriter | None = None
        self._task = asyncio.create_task(self._run())

    def send(self, message: EventMessage) -> bool:
        writer = self._writer
        # A device that does not read its messages must not fill the memory
        if writer is None or writer.transport.get_write_buffer_size() > _MAX_UNSENT_BYTES:
            return False
        writer.write(replace(message, sequence=self._sequence).to_bytes())
        self._sequence += 1
        return True

    def cancel(self) -> None:
        self._task.cancel()

    async def close(self) -> None:
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task

    async def _run(self) -> None:
        failures = 0
        while True:
            try:
                async with asyncio.timeout(_CONNECT_TIMEOUT):
                    reader, writer = await asyncio.open_connection(self._host, self._port)
                failures = 0
                await self._hold(reader, writer)
            except (OSError, UnicodeError) as error:
                _logger.info("No connection for events to %s: %s", self._host, error)
            await asyncio.sleep(_RETRY_DELAYS[min(failures, len(_RETRY_DELAYS) - 1)])
            failures += 1

    async def _hold(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        sock = writer.get_extra_info("socket")
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        self._sequence = 0
        self._writer = writer
        try:
            # Devices don't answer, so this only ends with the connection
            while await reader.read(4096):
                pass
        finally:
            self._writer = None
            # Sends what is left
            writer.close()
