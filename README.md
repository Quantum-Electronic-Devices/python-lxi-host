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

## SCPI commands

```python
from lxi_host.scpi import Identity, Instrument, Number, ScpiError, Session

laser = Instrument(Identity("Maker", "Laser", serial_number="42", firmware="1.0"))


@laser.command("SOURce:POWer", Number("W", minimum=0, maximum=5))
async def set_power(context, power):
    if context.user is None:
        raise ScpiError(-203, "log in first")
    await hardware.set_power(power)


@laser.command("MEASure:POWer?")
async def measure_power(context):
    return await hardware.measure_power()


answer = await Session(laser, user="alice").execute("SOUR:POW 20 mW;:MEAS:POW?")
```

Each client has its own `Session`, and with it its own error queue and status registers. Commands of
different clients run at the same time.

The library answers `*IDN?`, `*CLS`, `*ESE`, `*ESR?`, `*SRE`, `*STB?`, `*OPC`, `*WAI`,
`SYSTem:ERRor?` and `SYSTem:VERSion?` itself. IEEE 488.2 also requires `*RST` and `*TST?`. What they
do depends on the instrument, so the program has to add them.

`TcpServer` makes the instrument reachable over the network:

```python
from lxi_host.scpi import TcpServer

server = TcpServer(laser, port=5025)
await server.start()
...
await server.close()
```

A message ends with a newline. A raw TCP connection has no login, so `context.user` is `None`. A
program can run several servers, each with its own instrument and port.

## Development

Python 3.11 or newer on Linux or Windows.

    python -m pip install --require-hashes --only-binary :all: -r requirements-dev.txt
    python -m pip install --no-deps --no-build-isolation -e .
    ruff check
    ruff format --check
    pytest

`requirements-dev.txt` pins every library, with hashes, for development and CI. A program that uses
this package should pin its libraries in the same way. After a change of the dependencies in
`pyproject.toml`, or to get newer versions, write the file again with [uv](https://docs.astral.sh/uv/):

    uv pip compile pyproject.toml --group build --group lint --group test --universal --python-version 3.11 --generate-hashes --upgrade -o requirements-dev.txt

## Specifications

- [LXI specifications](https://public.lxistandard.org/specifications.html)
- [IVI specifications](https://www.ivifoundation.org/specifications/default.html): HiSLIP (IVI-6.1),
  SASL mechanisms (IVI-6.5) and SCPI-99

## Licence

GPL-3.0-or-later, see [LICENSE](LICENSE).
