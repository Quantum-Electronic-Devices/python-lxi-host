"""An example device for the LXI validator. It runs until it is stopped.

Its arguments are the IPv4 address, the PEM files of the certificate and of its private key, and the
IPv6 addresses. Without the latter, it is a device without IPv6. A link-local address needs the name
of its interface, as in fe80::1%eth0.

The password of the user admin is in the variable LXI_VALIDATOR_PASSWORD, as for the validator.
"""

import asyncio
import hmac
import ipaddress
import os
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from lxi_host.certificate_store import SECURITY_FUNCTION, CertificateStore
from lxi_host.clock import NANOSECONDS
from lxi_host.configuration import (
    HTTP,
    HTTPS,
    VXI11,
    ClientAuthentication,
    ClientCredential,
    CommonConfiguration,
    DeviceSpecificConfiguration,
    HiSLIP,
    Interface,
    IPv4,
    IPv4Addresses,
    IPv6,
    IPv6Address,
    IPv6Addresses,
    Network,
    SCPIRaw,
)
from lxi_host.configuration import Service as WebService
from lxi_host.discovery import Announcement, Service, identity_entries
from lxi_host.events import EventReceiver
from lxi_host.hislip import HislipServer, ScramKeys
from lxi_host.identification import ExtendedFunction, Identification, NetworkInterface
from lxi_host.ptp import ClockState, ClockStatus
from lxi_host.scpi import Context, Identity, Instrument, TcpServer
from lxi_host.timestamps import Timestamped, measure
from lxi_host.vxi11 import Vxi11Server
from lxi_host.web import IPv6Settings, NetworkSettings, SyncSettings, WebApp
from lxi_host.web.server import WebServer

USER = "admin"
PASSWORD = os.environ["LXI_VALIDATOR_PASSWORD"]
SCRAM_KEYS = ScramKeys.from_password(PASSWORD)
TAI_OFFSET = 37 * NANOSECONDS
"""TAI is ahead of UTC by this since 2017, because it has no leap seconds."""
IDENTITY = Identity("Example Maker", "Model 1", serial_number="42", firmware="1.0")


def identify(
    address: str,
    ipv6_addresses: Sequence[str],
    announcement: Announcement,
    lxi_domain: int,
) -> Identification:
    hostname = f"{announcement.hostname}.local"
    interfaces = [
        NetworkInterface(
            hostname=hostname,
            ip_addresses=[address],
            mac_address="02-00-00-00-00-01",
            address_strings=[
                f"TCPIP::{address}::hislip0::INSTR",
                f"TCPIP::{address}::inst0::INSTR",
                f"TCPIP::{address}::5025::SOCKET",
            ],
            ip_type="IPv4",
        )
    ]
    functions = [
        ExtendedFunction("LXI Clock Synchronization", "1.1"),
        ExtendedFunction("LXI Event Messaging", "1.1"),
        ExtendedFunction("LXI HiSLIP", "1.4"),
        ExtendedFunction("LXI Timestamped Data", "1.0"),
        ExtendedFunction("LXI VXI-11 Discovery and Identification", "1.1"),
        ExtendedFunction("LXI Wired Trigger Bus", "1.1"),
        SECURITY_FUNCTION,
    ]
    if ipv6_addresses:
        interfaces.append(
            NetworkInterface(
                hostname=hostname,
                ip_addresses=ipv6_addresses,
                mac_address="02-00-00-00-00-01",
                address_strings=[f"TCPIP::[{ip}]::hislip0::INSTR" for ip in ipv6_addresses],
                ip_type="IPv6",
            )
        )
        functions.append(ExtendedFunction("LXI IPv6", "2.1"))
    return Identification(
        "Example Maker",
        "Model 1",
        "42",
        "1.0",
        interfaces,
        user_description=announcement.service_name,
        extended_functions=functions,
        lxi_domain=lxi_domain,
    )


async def set_indicator(is_on: bool) -> None:
    print("The indicator is", "on" if is_on else "off")


class NetworkPage:
    """Keeps the settings, but doesn't change the computer."""

    def __init__(self, has_ipv6: bool) -> None:
        self._settings = NetworkSettings(
            "example",
            "Example device",
            is_automatic=True,
            hislip_port=4880,
            ipv6=IPv6Settings(has_privacy=True, is_enabled=True) if has_ipv6 else None,
        )

    async def read(self) -> NetworkSettings:
        return self._settings

    async def apply(self, settings: NetworkSettings) -> None:
        self._settings = settings


class SyncPage:
    """Changes the domain of the events. There is no trigger bus behind the other settings."""

    def __init__(self, receiver: EventReceiver) -> None:
        self._receiver = receiver
        self._settings = SyncSettings(wired_or_bias=[False] * 8, clock_domain=0)

    async def read(self) -> SyncSettings:
        return replace(self._settings, lxi_domain=self._receiver.domain)

    async def apply(self, settings: SyncSettings) -> None:
        assert settings.lxi_domain is not None
        self._receiver.domain = settings.lxi_domain
        self._settings = settings


def clock() -> int:
    """The clock of the computer, which follows no other one."""
    return time.time_ns() + TAI_OFFSET


async def read_clock() -> ClockStatus:
    name = "02-00-00-00-00-01"
    return ClockStatus(clock(), ClockState.MASTER, name, name, traceability="HAND_SET")


def add_automatic_addresses(ipv6: IPv6Addresses, addresses: Sequence[str]) -> IPv6Addresses:
    link_local: list[IPv6Address] = []
    others: list[IPv6Address] = []
    for address in addresses:
        is_link_local = ipaddress.IPv6Address(address).is_link_local
        (link_local if is_link_local else others).append(IPv6Address(address))
    return replace(ipv6, link_local=next(iter(link_local), None), global_=others)


class Settings:
    """Keeps what the LXI API writes, but doesn't change the computer."""

    def __init__(self, address: str, ipv6_addresses: Sequence[str]) -> None:
        services = [WebService("Human-Interface", True), WebService("API-LXISecurity", True)]
        interface = Interface(
            lxi_conformant="1.6",
            network=Network(
                IPv4(dhcp_enabled=True, mdns_enabled=True, ping_enabled=True),
                IPv6(mdns_enabled=True, ping_enabled=True) if ipv6_addresses else None,
            ),
            http=[HTTP(services=services)],
            https=[HTTPS(services=services)],
            hislip=HiSLIP(),
            scpi_raw=[SCPIRaw()],
            vxi11=VXI11(),
        )
        users = ClientAuthentication(credentials=[ClientCredential(USER)])
        self._common = CommonConfiguration(
            hsm_present=False, interfaces=[interface], client_authentication=users
        )
        self._ipv6_addresses = ipv6_addresses
        self._device_specific = DeviceSpecificConfiguration(
            ipv4=IPv4Addresses(address, "255.255.255.0"),
            ipv6=IPv6Addresses() if ipv6_addresses else None,
        )

    async def check_password(self, user: str, password: str) -> bool:
        return await check_password(user, password)

    async def check_key(self, key: str) -> bool:
        """Refuses everyone, because the validator uses the password."""
        return False

    async def read_common(self) -> CommonConfiguration:
        return self._common

    async def apply_common(self, configuration: CommonConfiguration) -> None:
        self._common = configuration

    async def read_device_specific(self) -> DeviceSpecificConfiguration:
        ipv6 = self._device_specific.ipv6
        if ipv6 is not None:
            # Clients can only write the static ones
            ipv6 = add_automatic_addresses(ipv6, self._ipv6_addresses)
        return replace(self._device_specific, ipv6=ipv6)

    async def apply_device_specific(self, configuration: DeviceSpecificConfiguration) -> None:
        self._device_specific = configuration


async def measure_with_time(context: Context) -> Timestamped[float]:
    return await measure(measure_voltage, clock)


async def measure_voltage() -> float:
    return 1.0


async def check_password(user: str, password: str) -> bool:
    return user == USER and hmac.compare_digest(password.encode(), PASSWORD.encode())


async def find_scram_keys(user: str) -> ScramKeys | None:
    return SCRAM_KEYS if user == USER else None


async def main() -> None:
    address = sys.argv[1]
    certificate, key = map(Path, sys.argv[2:4])
    hosts = [address, *sys.argv[4:]]
    # The name of the interface only has a meaning on this computer
    ipv6_addresses = [host.partition("%")[0] for host in hosts[1:]]
    entries = identity_entries("Example Maker", "Model 1", "42", "1.0")
    services = [
        Service("_http._tcp", 80),
        Service("_lxi._tcp", 80, entries),
        Service("_hislip._tcp", 4880, entries),
        Service("_scpi-raw._tcp", 5025, entries),
        Service("_vxi-11._tcp", 111, entries),
    ]
    announcement = Announcement(
        "Example Maker Model 1 - 42",
        "example",
        [address, *ipv6_addresses],
        services,
        # One of its addresses is enough to find the interface
        interfaces=[address, *ipv6_addresses[:1]],
    )
    await announcement.start()

    def reload_certificate() -> None:
        for web_server in web_servers:
            web_server.reload_certificate()
        hislip_server.reload_certificate()

    event_receiver = EventReceiver(hosts, clock=clock)
    with tempfile.TemporaryDirectory() as directory:
        store = CertificateStore(Path(directory), certificate, key, on_change=reload_certificate)
        app = WebApp(
            lambda: identify(address, ipv6_addresses, announcement, event_receiver.domain),
            set_indicator=set_indicator,
            network=NetworkPage(bool(ipv6_addresses)),
            settings=Settings(address, ipv6_addresses),
            certificates=store,
            sync=SyncPage(event_receiver),
            read_clock=read_clock,
        )
        # Other programs of the computer can have the same port on another address
        web_servers = [
            WebServer(app, store.active_file, store.active_file, host=host) for host in hosts
        ]
        instrument = Instrument(IDENTITY)
        instrument.command("MEASure:TIMed:VOLTage?")(measure_with_time)
        hislip_server = HislipServer(
            {"hislip0": instrument},
            certificate=store.active_file,
            key=store.active_file,
            check_password=check_password,
            find_scram_keys=find_scram_keys,
        )
        for server in (
            hislip_server,
            event_receiver,
            TcpServer(instrument),
            Vxi11Server({"inst0": instrument}),
        ):
            await server.start()
        for web_server in web_servers:
            await web_server.start()
        await asyncio.Event().wait()


asyncio.run(main())
