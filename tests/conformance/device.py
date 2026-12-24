"""An example device for the LXI validator. It runs until it is stopped.

Its arguments are the IP address and the PEM files of the certificate and of its private key. The
password of the user admin is in the variable LXI_VALIDATOR_PASSWORD, as for the validator.
"""

import asyncio
import hmac
import os
import sys
from pathlib import Path

from lxi_host.configuration import (
    HTTP,
    HTTPS,
    ClientAuthentication,
    ClientCredential,
    CommonConfiguration,
    DeviceSpecificConfiguration,
    HiSLIP,
    Interface,
    IPv4,
    IPv4Addresses,
    Network,
)
from lxi_host.configuration import Service as WebService
from lxi_host.discovery import Announcement, Service, identity_entries
from lxi_host.hislip import HislipServer
from lxi_host.identification import ExtendedFunction, Identification, NetworkInterface
from lxi_host.scpi import Identity, Instrument
from lxi_host.web import NetworkSettings, WebApp
from lxi_host.web.server import WebServer

USER = "admin"
IDENTITY = Identity("Example Maker", "Model 1", serial_number="42", firmware="1.0")


def identify(address: str, announcement: Announcement) -> Identification:
    interface = NetworkInterface(
        hostname=f"{announcement.hostname}.local",
        ip_addresses=[address],
        mac_address="02-00-00-00-00-01",
        address_strings=[f"TCPIP::{address}::hislip0::INSTR"],
    )
    return Identification(
        "Example Maker",
        "Model 1",
        "42",
        "1.0",
        [interface],
        user_description=announcement.service_name,
        extended_functions=[ExtendedFunction("LXI HiSLIP", "1.4")],
    )


async def set_indicator(is_on: bool) -> None:
    print("The indicator is", "on" if is_on else "off")


class NetworkPage:
    """Keeps the settings, but doesn't change the computer."""

    def __init__(self) -> None:
        self._settings = NetworkSettings(
            "example", "Example device", is_automatic=True, hislip_port=4880
        )

    async def read(self) -> NetworkSettings:
        return self._settings

    async def apply(self, settings: NetworkSettings) -> None:
        self._settings = settings


class Settings:
    """Keeps what the LXI API writes, but doesn't change the computer."""

    def __init__(self, address: str) -> None:
        services = [WebService("Human-Interface", True), WebService("API-LXISecurity", True)]
        interface = Interface(
            lxi_conformant="1.6",
            network=Network(IPv4(dhcp_enabled=True, mdns_enabled=True, ping_enabled=True)),
            http=[HTTP(services=services)],
            https=[HTTPS(services=services)],
            hislip=HiSLIP(),
        )
        users = ClientAuthentication(credentials=[ClientCredential(USER)])
        self._common = CommonConfiguration(
            hsm_present=False, interfaces=[interface], client_authentication=users
        )
        self._device_specific = DeviceSpecificConfiguration(
            ipv4=IPv4Addresses(address, "255.255.255.0")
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
        return self._device_specific

    async def apply_device_specific(self, configuration: DeviceSpecificConfiguration) -> None:
        self._device_specific = configuration


async def check_password(user: str, password: str) -> bool:
    expected = os.environ.get("LXI_VALIDATOR_PASSWORD", "")
    is_right = hmac.compare_digest(password.encode(), expected.encode())
    return user == USER and bool(expected) and is_right


async def main() -> None:
    address = sys.argv[1]
    certificate, key = map(Path, sys.argv[2:])
    entries = identity_entries("Example Maker", "Model 1", "42", "1.0")
    services = [
        Service("_http._tcp", 80),
        Service("_lxi._tcp", 80, entries),
        Service("_hislip._tcp", 4880, entries),
    ]
    announcement = Announcement(
        "Example Maker Model 1 - 42", "example", [address], services, interfaces=[address]
    )
    await announcement.start()
    app = WebApp(
        lambda: identify(address, announcement),
        set_indicator=set_indicator,
        network=NetworkPage(),
        settings=Settings(address),
    )
    await HislipServer(
        {"hislip0": Instrument(IDENTITY)},
        certificate=certificate,
        key=key,
        check_password=check_password,
    ).start()
    # On the runners of GitHub, another program can use port 443 of 127.0.0.2
    await WebServer(app, certificate, key, address).start()
    await asyncio.Event().wait()


asyncio.run(main())
