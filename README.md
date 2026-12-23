# python-lxi-host

The instrument side of LXI as a Python module that uses asyncio. A program that controls some
hardware uses it to appear on the network as an LXI device.

The library does not depend on a particular instrument. It is at an early stage, and nothing here
has been tested for LXI conformance.

## Planned parts

- SCPI commands that call Python coroutines
- SCPI over a raw TCP socket (port 5025)
- HiSLIP 2.0 (port 4880), including locking, TLS and login
- Discovery with mDNS and DNS-SD
- The LXI identification document and web pages
- The LXI API, and the settings of the LXI Security extended function
- VXI-11, for older clients

## Web pages

```python
from pathlib import Path

from lxi_host.identification import Identification, NetworkInterface
from lxi_host.web import WebApp


def identify():
    interface = NetworkInterface(hostname="device.local", ip_addresses=["192.168.1.2"])
    return Identification("Maker", "Model 1", "42", "1.0", [interface])


app = WebApp(identify, logo=Path("lxi-logo.png"))
```

`app` is an ASGI application with the LXI welcome page at `/lxi` and the identification document at
`/lxi/identification`. An ASGI server can run it alone or next to other pages, for example those of
Django. LXI requires HTTPS on port 443.

LXI also requires its logo on the pages. The LXI Consortium licenses the logo to manufacturers, so it
is not part of this library.

## SCPI commands

```python
from lxi_host.scpi import Identity, Instrument, Number, ScpiError, Session

instrument = Instrument(Identity("Maker", "Model 1", serial_number="42", firmware="1.0"))


@instrument.command("SOURce:VOLTage", Number("V", minimum=0, maximum=5))
async def set_voltage(context, voltage):
    if context.user is None:
        raise ScpiError(-203, "log in first")
    await hardware.set_voltage(voltage)


@instrument.command("MEASure:VOLTage?")
async def measure_voltage(context):
    return await hardware.measure_voltage()


answer = await Session(instrument, user="alice").execute("SOUR:VOLT 20 mV;:MEAS:VOLT?")
```

Each client has its own `Session`, and with it its own error queue and status registers. Commands of
different clients run at the same time.

The library answers `*IDN?`, `*CLS`, `*ESE`, `*ESR?`, `*SRE`, `*STB?`, `*OPC`, `*WAI`,
`SYSTem:ERRor?` and `SYSTem:VERSion?` itself. IEEE 488.2 also requires `*RST` and `*TST?`. What they
do depends on the instrument, so the program has to add them.

`TcpServer` makes the instrument reachable over the network:

```python
from lxi_host.scpi import TcpServer

server = TcpServer(instrument, port=5025)
await server.start()
...
await server.close()
```

A message ends with a newline. A raw TCP connection has no login, so `context.user` is `None`. A
program can run several servers, each with its own instrument and port.

## Development

Python 3.11 or newer on Linux or Windows.

    python -m pip install -e . --group lint --group test
    ruff check
    ruff format --check
    pytest

## Specifications

- [LXI specifications](https://public.lxistandard.org/specifications.html)
- [IVI specifications](https://www.ivifoundation.org/specifications/default.html): HiSLIP (IVI-6.1),
  SASL mechanisms (IVI-6.5) and SCPI-99

## Licence

GPL-3.0-or-later, see [LICENSE](LICENSE).
