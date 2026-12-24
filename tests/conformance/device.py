"""An example device for the LXI validator. It runs until it is stopped.

Its arguments are the IP address and the PEM files of the certificate and of its private key. The
password of the user admin is in the variable LXI_VALIDATOR_PASSWORD, as for the validator.
"""

import asyncio
import hmac
import os
import sys
import tempfile
from pathlib import Path

from lxi_host.certificate_store import SECURITY_FUNCTION, CertificateStore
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
from lxi_host.hislip import HislipServer, ScramKeys
from lxi_host.identification import ExtendedFunction, Identification, NetworkInterface
from lxi_host.scpi import Identity, Instrument
from lxi_host.web import NetworkSettings, WebApp
from lxi_host.web.server import WebServer

USER = "admin"
PASSWORD = os.environ["LXI_VALIDATOR_PASSWORD"]
SCRAM_KEYS = ScramKeys.from_password(PASSWORD)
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
        extended_functions=[ExtendedFunction("LXI HiSLIP", "1.4"), SECURITY_FUNCTION],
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
    return user == USER and hmac.compare_digest(password.encode(), PASSWORD.encode())


async def find_scram_keys(user: str) -> ScramKeys | None:
    return SCRAM_KEYS if user == USER else None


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

    def reload_certificate() -> None:
        web_server.reload_certificate()
        hislip_server.reload_certificate()

    with tempfile.TemporaryDirectory() as directory:
        store = CertificateStore(Path(directory), certificate, key, on_change=reload_certificate)
        app = WebApp(
            lambda: identify(address, announcement),
            set_indicator=set_indicator,
            network=NetworkPage(),
            settings=Settings(address),
            certificates=store,
        )
        # Other programs of the computer can have the same port on another address
        web_server = WebServer(app, store.active_file, store.active_file, host=address)
        hislip_server = HislipServer(
            {"hislip0": Instrument(IDENTITY)},
            certificate=store.active_file,
            key=store.active_file,
            check_password=check_password,
            find_scram_keys=find_scram_keys,
        )
        await hislip_server.start()
        await web_server.start()
        await asyncio.Event().wait()


asyncio.run(main())
