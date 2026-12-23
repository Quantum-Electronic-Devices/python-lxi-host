"""Announces the device on the network, so that clients find it without its address.

This uses mDNS and DNS-SD (LXI Device Specification 1.6.2, chapter 10).
"""

import asyncio
import ipaddress
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast, override

import ifaddr
from zeroconf import (  # type: ignore[attr-defined]  # AddressResolver is missing in __all__
    AddressResolver,
    DNSAddress,
    DNSService,
    InterfaceChoice,
    IPVersion,
    NonUniqueNameException,
    ServiceInfo,
)
from zeroconf.asyncio import AsyncZeroconf

_MAX_LABEL_BYTES = 63
_MAX_ENTRY_BYTES = 255
_LOOKUP_TIMEOUT_MS = 750
_IPV4_SIZE = 4
# How long a device that gives up its name needs to say so
_GOODBYE_TIME = 0.5


@dataclass(frozen=True)
class Service:
    """A service of the device, such as _lxi._tcp, and the entries of its TXT record."""

    type: str
    port: int
    entries: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for key, value in self.entries.items():
            if len(f"{key}={value}".encode()) > _MAX_ENTRY_BYTES:
                raise ValueError(f"The entry {key} is longer than {_MAX_ENTRY_BYTES} bytes")


def identity_entries(
    manufacturer: str, model: str, serial_number: str, firmware: str
) -> dict[str, str]:
    """Return the entries that LXI wants for all services except _http._tcp.

    The values are the four parts of the answer to *IDN?.
    """
    return {
        "txtvers": "1",
        "Manufacturer": manufacturer,
        "Model": model,
        "SerialNumber": serial_number,
        "FirmwareVersion": firmware,
    }


class Announcement:
    """Announces the services of one device under one service name and one hostname.

    If another device already uses a name, a number is appended. The attributes service_name and
    hostname hold the names in use after start(). LXI wants them to be stored and used again after
    a restart, which is left to the caller. After the network cable was plugged in again, call
    close() and then start(), because another device may have taken the names in the meantime.
    """

    def __init__(
        self,
        service_name: str,
        hostname: str,
        addresses: Sequence[str],
        services: Sequence[Service],
        interfaces: Sequence[str] | InterfaceChoice = InterfaceChoice.All,
        *,
        only_local_clients: bool = False,
    ) -> None:
        """The addresses can be IPv4 and IPv6 addresses.

        By default, the services are announced on all interfaces, over IPv4 if there is an IPv4
        address, and over IPv6 if there is an IPv6 address. Otherwise, interfaces has the addresses
        of the interfaces to use.

        LXI Security wants only_local_clients. Then the device ignores everything that does not
        come from the subnet of one of its interfaces, which are looked up in start().
        """
        self.service_name = service_name
        self.hostname = hostname
        self._wanted_service_name = service_name
        self._wanted_hostname = hostname
        self._addresses = {ipaddress.ip_address(address).packed for address in addresses}
        self._services = services
        self._interfaces = interfaces
        self._only_local_clients = only_local_clients
        self._zeroconf: AsyncZeroconf | None = None
        self._infos: list[ServiceInfo] = []

    async def start(self) -> None:
        """Find free names and announce the services."""
        if self._zeroconf is not None:
            raise RuntimeError("The services are already announced")
        zeroconf = AsyncZeroconf(self._interfaces, ip_version=self._ip_version)
        self._zeroconf = zeroconf
        try:
            if self._only_local_clients:
                await _ignore_remote_clients(zeroconf)
            await self._claim_names(zeroconf)
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        """Tell the network that the services are gone."""
        zeroconf, self._zeroconf = self._zeroconf, None
        if zeroconf is not None:
            await zeroconf.async_unregister_all_services()
            await zeroconf.async_close()

    @property
    def _ip_version(self) -> IPVersion | None:
        """None leaves the choice to zeroconf, which looks at the interfaces."""
        if not isinstance(self._interfaces, InterfaceChoice):
            return None
        sizes = {len(address) for address in self._addresses}
        if sizes == {_IPV4_SIZE}:
            return IPVersion.V4Only
        return IPVersion.V6Only if _IPV4_SIZE not in sizes else IPVersion.All

    async def _claim_names(self, zeroconf: AsyncZeroconf) -> None:
        hostname_number = service_number = 1
        while True:
            hostname_number = await self._claim_hostname(zeroconf, hostname_number)
            service_number = await self._claim_service_name(zeroconf, service_number)
            # A device that has started at the same moment did not see these names either
            keeps_hostname = self._keeps_hostname(zeroconf)
            keeps_service_name = self._keeps_service_name(zeroconf)
            if keeps_hostname is keeps_service_name is None:
                return
            if keeps_hostname is not False and keeps_service_name is not False:
                # The goodbye of the other device also removes what is the same for both
                await asyncio.sleep(_GOODBYE_TIME)
                await asyncio.gather(
                    *[await zeroconf.async_update_service(info) for info in self._infos]
                )
                return
            await zeroconf.async_unregister_all_services()
            if keeps_hostname is False:
                hostname_number += 1
            service_number += 1

    def _keeps_hostname(self, zeroconf: AsyncZeroconf) -> bool | None:
        """Compare the addresses of all devices with this hostname. None if there is no other.

        All of them compare the same, so only one keeps the name. RFC 6762, chapter 8.2, decides
        between devices in this way.
        """
        others = {
            record.address
            for record in zeroconf.zeroconf.cache.entries_with_name(f"{self.hostname}.local.")
            if isinstance(record, DNSAddress)
        } - self._addresses
        if not others:
            return None
        # IPv6 comes after IPv4
        own_address = max(self._addresses, key=_address_order)
        return own_address == max(own_address, *others, key=_address_order)

    def _keeps_service_name(self, zeroconf: AsyncZeroconf) -> bool | None:
        """Compare the hostnames of all devices with this service name, like the addresses."""
        own_server = f"{self.hostname}.local.".lower()
        others = {
            record.server.lower()
            for info in self._infos
            for record in zeroconf.zeroconf.cache.entries_with_name(info.name)
            if isinstance(record, DNSService)
        } - {own_server}
        return own_server > max(others) if others else None

    async def _claim_hostname(self, zeroconf: AsyncZeroconf, number: int) -> int:
        """Find a free hostname, starting with this number. Return the number that is free."""
        while True:
            self.hostname = _numbered(self._wanted_hostname, number)
            resolver = AddressResolver(f"{self.hostname}.local.")
            await resolver.async_request(zeroconf.zeroconf, _LOOKUP_TIMEOUT_MS)
            # The operating system may already announce the hostname of this computer
            if self._addresses.issuperset(resolver.addresses_by_version(IPVersion.All)):
                return number
            number += 1

    async def _claim_service_name(self, zeroconf: AsyncZeroconf, number: int) -> int:
        """Announce the services under the first free name, like _claim_hostname()."""
        while True:
            self.service_name = _numbered(self._wanted_service_name, number)
            # All services need the same name, so a conflict of one renames all of them
            self._infos = [self._describe(service) for service in self._services]
            results = await asyncio.gather(
                *(zeroconf.async_register_service(info) for info in self._infos),
                return_exceptions=True,
            )
            errors = [result for result in results if isinstance(result, BaseException)]
            if not errors:
                await asyncio.gather(
                    *(result for result in results if not isinstance(result, BaseException))
                )
                return number
            for error in errors:
                if not isinstance(error, NonUniqueNameException):
                    raise error
            await zeroconf.async_unregister_all_services()
            number += 1

    def _describe(self, service: Service) -> ServiceInfo:
        return ServiceInfo(
            f"{service.type}.local.",
            f"{self.service_name}.{service.type}.local.",
            port=service.port,
            properties=dict(service.entries),
            server=f"{self.hostname}.local.",
            addresses=list(self._addresses),
        )


def _address_order(address: bytes) -> tuple[int, bytes]:
    return len(address), address


class _LocalFilter(asyncio.DatagramProtocol):
    """Drops the packets that come from another subnet, and hands on everything else."""

    def __init__(self, protocol: asyncio.DatagramProtocol) -> None:
        self._protocol = protocol
        self._networks = [
            ipaddress.ip_network(
                f"{ip.ip if isinstance(ip.ip, str) else ip.ip[0]}/{ip.network_prefix}", strict=False
            )
            for adapter in ifaddr.get_adapters()
            for ip in adapter.ips
        ]

    @override
    def datagram_received(self, data: bytes, addr: tuple[str | Any, int]) -> None:
        source = ipaddress.ip_address(addr[0])
        # A socket for both versions shows IPv4 addresses like this
        source = getattr(source, "ipv4_mapped", None) or source
        if any(source in network for network in self._networks):
            self._protocol.datagram_received(data, addr)

    @override
    def error_received(self, exc: Exception) -> None:
        self._protocol.error_received(exc)

    @override
    def connection_lost(self, exc: Exception | None) -> None:
        self._protocol.connection_lost(exc)


async def _ignore_remote_clients(zeroconf: AsyncZeroconf) -> None:
    # The package has no setting for this
    await zeroconf.zeroconf.async_wait_for_start()
    for reader in zeroconf.zeroconf.engine.readers:
        protocol = cast(asyncio.DatagramProtocol, reader.transport.get_protocol())
        reader.transport.set_protocol(_LocalFilter(protocol))


def _numbered(name: str, number: int) -> str:
    """Append the number, except for the first try. Shorten the name to what DNS allows."""
    suffix = f"-{number}" if number > 1 else ""
    limit = _MAX_LABEL_BYTES - len(suffix)
    return name.encode()[:limit].decode(errors="ignore") + suffix
