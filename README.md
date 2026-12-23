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
