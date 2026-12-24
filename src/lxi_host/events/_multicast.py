"""The multicast groups of the events, on the network interfaces of the device."""

import logging
import socket
import struct
import sys
from collections.abc import Sequence
from typing import NamedTuple

import ifaddr

_logger = logging.getLogger(__name__)

GROUP_IPV4 = "224.0.23.159"
GROUP_IPV6 = "ff02::138"

# From the headers of Linux, Python doesn't have them
_LINUX_IP_MULTICAST_ALL = 49
_LINUX_IPV6_MULTICAST_ALL = 29


class Interface(NamedTuple):
    """A network interface, for one version of IP."""

    address: str
    scope: int
    """The number of the interface. Only for IPv6."""

    @property
    def is_ipv6(self) -> bool:
        return ":" in self.address

    @property
    def family(self) -> socket.AddressFamily:
        return socket.AF_INET6 if self.is_ipv6 else socket.AF_INET


def find_interfaces(addresses: Sequence[str] | None) -> list[Interface]:
    """Return the interfaces with these addresses, or all."""
    found = []
    # The scope after the % is the interface, which is known here
    wanted = {address.partition("%")[0] for address in addresses or ()}
    for adapter in ifaddr.get_adapters():
        candidates = [
            Interface(ip.ip, 0) if isinstance(ip.ip, str) else Interface(ip.ip[0], ip.ip[2])
            for ip in adapter.ips
        ]
        if addresses is not None:
            candidates = [item for item in candidates if item.address in wanted]
        # One address is enough to reach the interface. Only the link-local one has a scope.
        ipv4 = [item for item in candidates if not item.is_ipv6]
        ipv6 = [
            Interface(item.address, item.scope or adapter.index or 0)
            for item in sorted(candidates, key=lambda item: -item.scope)
            if item.is_ipv6
        ]
        found += ipv4[:1] + ipv6[:1]
    return found


def open_receivers(interfaces: Sequence[Interface], port: int) -> list[socket.socket]:
    """Return a socket for each interface. It only gets what arrives there for the group."""
    sockets = []
    for interface in interfaces:
        try:
            sockets.append(_open_receiver(interface, port))
        except OSError as error:
            # For example an interface that has no multicast
            _logger.warning("No events over multicast on %s: %s", interface.address, error)
    return sockets


def open_sender(interfaces: Sequence[Interface]) -> list[tuple[Interface, socket.socket]]:
    """Return a socket for each interface. It has a port of its own."""
    sockets = []
    for interface in interfaces:
        sock = socket.socket(interface.family, socket.SOCK_DGRAM)
        try:
            sock.setblocking(False)
            if interface.is_ipv6:
                sock.bind((interface.address, 0, 0, interface.scope))
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, interface.scope)
            else:
                sock.bind((interface.address, 0))
                address = socket.inet_aton(interface.address)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, address)
        except OSError as error:
            sock.close()
            _logger.warning("No events over multicast from %s: %s", interface.address, error)
        else:
            sockets.append((interface, sock))
    return sockets


def _open_receiver(interface: Interface, port: int) -> socket.socket:
    sock = socket.socket(interface.family, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        # Several programs of a computer can get the same multicast messages
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        is_windows = sys.platform == "win32"
        if interface.is_ipv6:
            address = interface.address if is_windows else GROUP_IPV6
            sock.bind((address, port, 0, interface.scope))
            group = socket.inet_pton(socket.AF_INET6, GROUP_IPV6)
            membership = group + struct.pack("@I", interface.scope)
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP, membership)
        else:
            sock.bind((interface.address if is_windows else GROUP_IPV4, port))
            membership = socket.inet_aton(GROUP_IPV4) + socket.inet_aton(interface.address)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        if sys.platform == "linux":
            # Otherwise the socket also gets the messages of interfaces that others have joined
            if interface.is_ipv6:
                sock.setsockopt(socket.IPPROTO_IPV6, _LINUX_IPV6_MULTICAST_ALL, 0)
            else:
                sock.setsockopt(socket.IPPROTO_IP, _LINUX_IP_MULTICAST_ALL, 0)
    except OSError:
        sock.close()
        raise
    return sock
