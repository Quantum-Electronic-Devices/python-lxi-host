"""An example device for the LXI validator. It runs until it is stopped.

Its arguments are the IP address and the PEM files of the certificate and of its private key.
"""

import asyncio
import sys
from pathlib import Path

from lxi_host.discovery import Announcement, Service, identity_entries
from lxi_host.hislip import HislipServer
from lxi_host.identification import ExtendedFunction, Identification, NetworkInterface
from lxi_host.scpi import Identity, Instrument
from lxi_host.web import NetworkSettings, WebApp
from lxi_host.web.server import WebServer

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


class Network:
    """Keeps the settings, but doesn't change the computer."""

    def __init__(self) -> None:
        self._settings = NetworkSettings(
            "example", "Example device", is_automatic=True, hislip_port=4880
        )

    async def read(self) -> NetworkSettings:
        return self._settings

    async def apply(self, settings: NetworkSettings) -> None:
        self._settings = settings


async def check_password(user: str, password: str) -> bool:
    """Refuses everyone, because the validator only needs the anonymous login of HiSLIP."""
    return False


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
        network=Network(),
        check_password=check_password,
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
