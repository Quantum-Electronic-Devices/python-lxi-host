"""Announces the device on the network, so that clients find it without its address.

This uses mDNS and DNS-SD (LXI Device Specification 1.6.2, chapter 10).
"""

import asyncio
import ipaddress
import logging
import re
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import cast, override

import ifaddr
from zeroconf import (  # type: ignore[attr-defined]  # some are missing in __all__
    DNSAddress,
    DNSOutgoing,
    DNSQuestion,
    DNSService,
    InterfaceChoice,
    IPVersion,
    NonUniqueNameException,
    RecordUpdateListener,
    ServiceInfo,
)
from zeroconf.asyncio import AsyncZeroconf
from zeroconf.const import (
    _CLASS_IN,
    _DNS_HOST_TTL,
    _FLAGS_QR_QUERY,
    _TYPE_A,
    _TYPE_AAAA,
)

_MAX_LABEL_BYTES = 63
_MAX_ENTRY_BYTES = 255
# RFC 6762, chapter 8.1, asks three times for a name, because a packet can get lost. Only the first
# answer comes directly, because it can end up at another program on this computer.
_PROBES = 3
_PROBE_INTERVAL = 0.25
_IPV4_SIZE = 4
# How long a device that gives up its name needs to say so
_GOODBYE_TIME = 0.5
# How long another device that has to give up its names may take until it does so
_YIELD_TIME = 3.0
_NUMBERED_SERVICE_NAME = re.compile(r"(.+) \(([2-9]|[1-9][0-9]{1,3})\)", re.ASCII | re.DOTALL)

_logger = logging.getLogger(__name__)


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

    If another device already uses a name, or starts to use it later, a number is appended, such as
    "Name (2)" and "name-2". The attributes service_name and hostname hold the names in use after
    start(). LXI wants them to be stored and used again after a restart, for example with
    save_names. After the network cable was plugged in again, call close() and then start(),
    because another device may have taken the names in the meantime.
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
        save_names: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> None:
        """The addresses can be IPv4 and IPv6 addresses.

        By default, the services are announced on all interfaces, over IPv4 if there is an IPv4
        address, and over IPv6 if there is an IPv6 address. Otherwise, interfaces has the addresses
        of the interfaces to use.

        macOS can only use one of the two versions. This is IPv4 by default, and clients still get
        the IPv6 addresses. If you give interfaces there, all must have the same version.

        LXI Security wants only_local_clients. Then the device ignores everything that does not
        come from the subnet of one of its interfaces, which are looked up in start().

        save_names gets the service name and the hostname each time they change because of another
        device.
        """
        self.service_name: str = service_name
        self.hostname: str = hostname
        # A stored name can already have a number
        match = _NUMBERED_SERVICE_NAME.fullmatch(service_name)
        self._wanted_service_name = match[1] if match else service_name
        self._first_service_number = int(match[2]) if match else 1
        self._wanted_hostname = hostname
        self._addresses = {ipaddress.ip_address(address).packed for address in addresses}
        self._services = services
        self._interfaces = interfaces
        self._only_local_clients = only_local_clients
        self._zeroconf: AsyncZeroconf | None = None
        self._infos: list[ServiceInfo] = []
        self._hostname_number = 1
        self._service_number = self._first_service_number
        self._save_names = save_names
        self._saved_names = service_name, hostname
        self._watcher: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Find free names and announce the services."""
        if self._zeroconf is not None:
            raise RuntimeError("The services are already announced")
        zeroconf = AsyncZeroconf(self._interfaces, ip_version=self._ip_version)
        self._zeroconf = zeroconf
        self._hostname_number = 1
        self._service_number = self._first_service_number
        try:
            if self._only_local_clients:
                await _ignore_remote_clients(zeroconf)
            await self._claim_names(zeroconf)
            await self._report_names()
            self._watcher = asyncio.create_task(self._watch_names(zeroconf))
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        """Tell the network that the services are gone."""
        watcher, self._watcher = self._watcher, None
        if watcher is not None:
            watcher.cancel()
            await asyncio.wait([watcher])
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
        if _IPV4_SIZE not in sizes:
            return IPVersion.V6Only
        # A socket for both versions does not receive anything over IPv4 on macOS
        if len(sizes) == 1 or sys.platform == "darwin":
            return IPVersion.V4Only
        return IPVersion.All

    async def _claim_names(self, zeroconf: AsyncZeroconf) -> None:
        while True:
            await self._claim_hostname(zeroconf)
            await self._claim_service_name(zeroconf)
            # A device that has started at the same moment did not see these names either
            keeps_hostname = self._keeps_hostname(zeroconf)
            keeps_service_name = self._keeps_service_name(zeroconf)
            if keeps_hostname is keeps_service_name is None:
                return
            if keeps_hostname is not False and keeps_service_name is not False:
                await self._announce_again(zeroconf)
                return
            await zeroconf.async_unregister_all_services()
            if keeps_hostname is False:
                self._hostname_number += 1
            self._service_number += 1

    async def _announce_again(self, zeroconf: AsyncZeroconf) -> None:
        """Repair what the goodbye of a device with the same names has removed."""
        await asyncio.sleep(_GOODBYE_TIME)
        await asyncio.gather(*[await zeroconf.async_update_service(info) for info in self._infos])

    async def _watch_names(self, zeroconf: AsyncZeroconf) -> None:
        """Change the names when another device uses them too (RFC 6762, chapter 9).

        That device may have come from another network, so it did not see these names either.
        """
        has_news = asyncio.Event()
        zeroconf.zeroconf.async_add_listener(_Listener(has_news.set), None)
        while True:
            try:
                await self._resolve_conflict(zeroconf)
            except Exception:
                _logger.exception("The device could not change its names")
            await has_news.wait()
            has_news.clear()

    async def _resolve_conflict(self, zeroconf: AsyncZeroconf) -> None:
        if not self._has_conflict(zeroconf):
            return
        if await self._outlast(zeroconf):
            await self._announce_again(zeroconf)
            return
        has_hostname_conflict = self._keeps_hostname(zeroconf) is not None
        old_names = self.service_name, self.hostname
        # A goodbye would also remove the services of the other device
        shared = [info for info in self._infos if self._get_other_servers(zeroconf, info)]
        zeroconf.zeroconf.registry.async_remove(shared)
        await zeroconf.async_unregister_all_services()
        if has_hostname_conflict:
            self._hostname_number += 1
        self._service_number += 1
        await self._claim_names(zeroconf)
        _logger.warning(
            "Another device uses the names %r and %r. The new ones are %r and %r",
            *old_names,
            self.service_name,
            self.hostname,
        )
        await self._report_names()

    def _has_conflict(self, zeroconf: AsyncZeroconf) -> bool:
        keeps = self._keeps_hostname(zeroconf), self._keeps_service_name(zeroconf)
        return keeps != (None, None)

    async def _outlast(self, zeroconf: AsyncZeroconf) -> bool:
        """Wait for the other device to give up the names, if this one may keep them.

        If both gave them up, they could meet again at the next name. Return False if this device
        has to give them up, also because the other one does not follow the rules.
        """
        end = asyncio.get_running_loop().time() + _YIELD_TIME
        while self._has_conflict(zeroconf):
            keeps = self._keeps_hostname(zeroconf), self._keeps_service_name(zeroconf)
            if False in keeps or asyncio.get_running_loop().time() > end:
                return False
            await asyncio.sleep(_PROBE_INTERVAL)
        return True

    async def _report_names(self) -> None:
        names = self.service_name, self.hostname
        if self._save_names is None or names == self._saved_names:
            return
        try:
            await self._save_names(*names)
        except Exception:
            # The device can still be found, but may start with the old names the next time
            _logger.exception("The new names could not be saved")
        else:
            self._saved_names = names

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
            server for info in self._infos for server in self._get_other_servers(zeroconf, info)
        }
        return own_server > max(others) if others else None

    def _get_other_servers(self, zeroconf: AsyncZeroconf, info: ServiceInfo) -> set[str]:
        """Return the hostnames of the other devices with this service."""
        return {
            record.server.lower()
            for record in zeroconf.zeroconf.cache.entries_with_name(info.name)
            if isinstance(record, DNSService)
        } - {f"{self.hostname}.local.".lower()}

    async def _claim_hostname(self, zeroconf: AsyncZeroconf) -> None:
        """Find a free hostname, starting with the current number."""
        while True:
            self.hostname = _numbered(self._wanted_hostname, "-{}", self._hostname_number)
            for number in range(_PROBES):
                zeroconf.zeroconf.async_send(self._create_probe(number))
                await asyncio.sleep(_PROBE_INTERVAL)
            # The operating system may already announce the hostname of this computer
            if self._keeps_hostname(zeroconf) is None:
                return
            self._hostname_number += 1

    def _create_probe(self, number: int) -> DNSOutgoing:
        """Ask who has the hostname.

        The own addresses show that this is a probe. Other devices answer these immediately, but
        other questions only once per second.
        """
        name = f"{self.hostname}.local."
        probe = DNSOutgoing(_FLAGS_QR_QUERY)
        # python-zeroconf doesn't answer a question for all types with addresses
        kinds = [_TYPE_A, _TYPE_AAAA]
        if number % 2:
            # It also ignores a question to everyone if it is the same as the one before
            kinds.reverse()
        for kind in kinds:
            question = DNSQuestion(name, kind, _CLASS_IN)
            question.unicast = number == 0
            probe.add_question(question)
        for address in self._addresses:
            kind = _TYPE_A if len(address) == _IPV4_SIZE else _TYPE_AAAA
            # add_authorative_answer() takes only pointers
            probe.authorities.append(
                DNSAddress(name, kind, _CLASS_IN, _DNS_HOST_TTL, address)  # type: ignore[arg-type]
            )
        return probe

    async def _claim_service_name(self, zeroconf: AsyncZeroconf) -> None:
        """Announce the services under the first free name, like _claim_hostname()."""
        while True:
            self.service_name = _numbered(self._wanted_service_name, " ({})", self._service_number)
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
                return
            for error in errors:
                if not isinstance(error, NonUniqueNameException):
                    raise error
            await zeroconf.async_unregister_all_services()
            self._service_number += 1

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


class _Listener(RecordUpdateListener):
    """Calls a function after each packet with news from the network."""

    def __init__(self, on_news: Callable[[], None]) -> None:
        self._on_news = on_news

    @override
    def async_update_records(self, *_: object) -> None:
        """The cache does not have the records yet."""

    @override
    def async_update_records_complete(self) -> None:
        self._on_news()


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
    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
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


def _numbered(name: str, form: str, number: int) -> str:
    """Append the number, except for the first try. Shorten the name to what DNS allows."""
    suffix = form.format(number) if number > 1 else ""
    limit = _MAX_LABEL_BYTES - len(suffix)
    return name.encode()[:limit].decode(errors="ignore") + suffix
