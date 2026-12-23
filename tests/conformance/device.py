"""An example device for the LXI validator. It runs until it is stopped.

Its arguments are the PEM files of the certificate and of its private key.
"""

import asyncio
import sys
from pathlib import Path

from lxi_host.hislip import HislipServer
from lxi_host.identification import ExtendedFunction, Identification, NetworkInterface
from lxi_host.scpi import Identity, Instrument
from lxi_host.web import WebApp
from lxi_host.web.server import WebServer

IDENTITY = Identity("Example Maker", "Model 1", serial_number="42", firmware="1.0")


def identify() -> Identification:
    interface = NetworkInterface(
        hostname="example.local",
        ip_addresses=["127.0.0.1"],
        mac_address="02-00-00-00-00-01",
        address_strings=["TCPIP::127.0.0.1::hislip0::INSTR"],
    )
    return Identification(
        "Example Maker",
        "Model 1",
        "42",
        "1.0",
        [interface],
        extended_functions=[ExtendedFunction("LXI HiSLIP", "1.4")],
    )


async def main() -> None:
    certificate, key = map(Path, sys.argv[1:])
    await HislipServer({"hislip0": Instrument(IDENTITY)}).start()
    await WebServer(WebApp(identify), certificate, key).start()
    await asyncio.Event().wait()


asyncio.run(main())
