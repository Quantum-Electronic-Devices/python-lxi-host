[![Tests](https://github.com/Quantum-Electronic-Devices/python-lxi-host/actions/workflows/tests.yml/badge.svg?branch=master)](https://github.com/Quantum-Electronic-Devices/python-lxi-host/actions/workflows/tests.yml)
[![Coverage](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/Quantum-Electronic-Devices/python-lxi-host/python-coverage-comment-action-data/endpoint.json)](https://github.com/Quantum-Electronic-Devices/python-lxi-host/tree/python-coverage-comment-action-data)
[![PyPI](https://img.shields.io/pypi/v/lxi-host)](https://pypi.org/project/lxi-host/)
[![Python version](https://img.shields.io/python/required-version-toml?tomlFilePath=https://raw.githubusercontent.com/Quantum-Electronic-Devices/python-lxi-host/master/pyproject.toml)](pyproject.toml)
[![License: GPL v3 or later](https://img.shields.io/badge/License-GPL%20v3%2B-blue.svg)](LICENSE)
[![Code style: Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)

# python-lxi-host

The instrument side of LXI as a Python module that uses asyncio. A program that controls some
hardware uses it to appear on the network as an LXI device.

The library does not depend on a particular instrument. CI checks an example device with an
[LXI validator](https://github.com/Quantum-Electronic-Devices/lxi-validator). This does not replace the
conformance test of the LXI Consortium, which has not been done yet. The wired trigger bus and the
synchronization with another clock have not been tried with real hardware.

<!-- START doctoc generated TOC please keep comment here to allow auto update -->
<!-- DON'T EDIT THIS SECTION, INSTEAD RE-RUN doctoc TO UPDATE -->

## Contents

- [Installation](#installation)
- [Features](#features)
- [Web pages](#web-pages)
- [Clock synchronization](#clock-synchronization)
- [SCPI commands](#scpi-commands)
- [Discovery](#discovery)
- [Events](#events)
- [Event log](#event-log)
- [Development](#development)
- [Specifications](#specifications)
- [Licence](#licence)

<!-- END doctoc -->

## Installation

Python 3.13 or newer:

    python -m pip install "lxi-host[web,certificates]"

The extras are optional. `web` is for the HTTPS server, `certificates` creates certificates, and
`http2` adds HTTP/2.

## Features

- SCPI commands that call Python coroutines
- SCPI over a raw TCP socket (port 5025), also with TLS
- HiSLIP 2.0 (port 4880), including locking, TLS and login
- Discovery with mDNS and DNS-SD
- The LXI identification document and web pages
- The LXI API, and the settings of the LXI Security extended function
- VXI-11, for older clients
- Events, their log, the trigger bus, and the clock of IEEE 1588 (PTP)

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
Django.

LXI requires its logo on the pages. The LXI Consortium licenses the logo to manufacturers, so it
is not part of this library.

### HTTPS

LXI requires HTTPS on port 443. `WebServer` provides it inside the program, with
[uvicorn](https://uvicorn.dev/). It needs the extra `web` of this package, and a certificate with its
key:

```python
from lxi_host.web.server import WebServer

server = WebServer(app, certificate=Path("device.crt"), key=Path("device.key"))
await server.start()
...
await server.close()
```

A new device can create its own certificate, with the extra `certificates` of this package:

```python
from lxi_host.certificates import ensure_certificate

ensure_certificate(
    Path("device.crt"),
    Path("device.key"),
    common_name="Maker Model 1 - 42",
    manufacturer="Maker",
    model="Model 1",
    serial_number="42",
    hostnames=["device.local"],
)
```

It never expires, and existing files are kept. Browsers warn about it until the user imports it.

Clients that use HTTP on port 80 are sent to HTTPS. `redirect_port=None` turns this off.

After the files have changed, `server.reload_certificate()` uses the new ones without a restart.

> [!NOTE]
> As far as Python allows it, the servers follow the recommendations of the German BSI for TLS,
> [TR-02102-2](https://www.bsi.bund.de/SharedDocs/Downloads/EN/BSI/Publications/TechGuidelines/TG02102/BSI-TR-02102-2.pdf?__blob=publicationFile).
> It no longer recommends certificates that are signed with RSA and PKCS #1 v1.5. They still work, but
> the servers log a warning. Better use a certificate that is signed with ECDSA or RSA-PSS.

HTTP/2 is available with `http2=True` and the extra `http2`. It is off by default.

> [!NOTE]
> HTTP/2 is experimental, because the package behind it, [zttp](https://pypi.org/project/zttp/), is
> experimental and according to its authors not ready for production.

Linux only lets programs with the right to do so listen on ports below 1024.

### Indicator and settings

LXI requires an indicator that shows which device belongs to the page, for example a light.
`WebApp(identify, set_indicator=blink)` adds a button for it, and calls `await blink(True)` or
`await blink(False)`. If something else can turn the indicator on or off too, for example a SCPI
command, add `get_indicator=is_blinking`. The page then shows what `await is_blinking()` returns.

A page for the network settings is required too. The library provides the page and its password, and
the program reads and changes the settings of the system:

```python
from lxi_host.web import NetworkSettings


class Network:
    async def read(self):
        return NetworkSettings("device", "Maker Model 1", is_automatic=True)

    async def apply(self, settings):
        await system.configure(settings)


app = WebApp(identify, network=Network(), check_password=check_password)
```

`check_password` is a coroutine function that gets the user name and the password, and returns `True`
if they are right. The page is at `/network` and needs HTTPS. If the device has IPv6, add
`ipv6=IPv6Settings()` to the settings.

A device with LXI events, a trigger bus or IEEE 1588 also needs a page for these settings. It works
the same way, is at `/sync`, and has the same password:

```python
from lxi_host.web import SyncSettings


class Synchronization:
    async def read(self):
        return SyncSettings(lxi_domain=events.domain)

    async def apply(self, settings):
        events.domain = settings.lxi_domain


app = WebApp(identify, sync=Synchronization(), check_password=check_password)
```

### LXI API

Other programs can read and change the settings with the LXI API, if the program provides them with
the methods of `lxi_host.web.DeviceSettings`:

```python
app = WebApp(identify, settings=Settings())
```

The settings are documents from `lxi_host.configuration`. Everyone can read them, without the users.
Changes need HTTPS, and a password or key. The page for the network settings then has the same users,
so leave out `check_password`.

A device can have settings that LXI does not define. They are elements with a namespace of the
manufacturer, in the `extensions` of the interface:

```python
from lxi_host.configuration import Extension, Interface

trigger = Extension("{urn:maker}Trigger", {"port": "5000", "unsecureEnabled": "true"})
interface = Interface(extensions=[trigger])
```

`unsecureEnabled` is required for everything that can make the device unsecure. While it is `true`, the
device tells its clients that it is in the unsecure mode. If a client leaves out the element, the
device has to turn it off.

The LXI API can also give the device a certificate from a certificate authority:

```python
from lxi_host.certificate_store import CertificateStore

store = CertificateStore(
    Path("certificates"),
    Path("device.crt"),
    Path("device.key"),
    on_change=lambda: server.reload_certificate(),
)
app = WebApp(identify, settings=Settings(), certificates=store)
server = WebServer(app, certificate=store.active_file, key=store.active_file)
```

Add `SECURITY_FUNCTION` from the same module to the `extended_functions` of the identification if the
device supports LXI Security.

If the device needs a while for new settings, or a restart, `get_pending` tells the clients about it:

```python
from lxi_host.web import Pending


async def get_pending():
    if system.needs_restart:
        return Pending("Restart the device to use the new settings")
    if system.is_changing:
        return Pending("The network starts again", seconds=10)
    return None


app = WebApp(identify, settings=Settings(), get_pending=get_pending)
```

## Clock synchronization

The library doesn't implement IEEE 1588 (PTP) itself. On Linux, it uses the clock that `ptp4l` of
[linuxptp](https://linuxptp.sourceforge.net) synchronizes:

```python
from lxi_host.linuxptp import PtpService, read_time

service = PtpService(domain=0)
app = WebApp(
    identify,
    sync=Synchronization(),
    read_clock=service.read_status,
    check_password=check_password,
)
```

The pages then show the state of the clock. `read_time` is the `clock` for the events and their log.
`ptp4l`, or `phc2sys` for network cards with a clock of their own, must be set up to control the clock
of the system. With another implementation of PTP, `read_clock` is a coroutine function that returns a
`ClockStatus`.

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

A query can return a `str`, `bool`, `int`, `float`, `Decimal`, or a list of them. A `Decimal` keeps all
of its digits. For the words of a `Choice`, return the value that the command got, or a `Word` such as
`Word("FIXed")`. The client gets the short form `FIX`, as SCPI requires.

`ChannelList` is for lists of channels such as `(@1,2:4)`:

```python
@instrument.command("MEASure:TEMPerature?", ChannelList(range(1, 9)))  # it has the channels 1 to 8
async def measure_temperature(context, channels):
    return [await hardware.measure_temperature(channel) for channel in channels]
```

With `add_path_commands()`, clients can give names to such lists, for example with
`ROUTe:PATH:DEFine INPUTS,(@1:4)`, and then write `(@INPUTS,7)`:

```python
switches = ChannelList(range(1, 9))
switches.add_path_commands(instrument)


@instrument.command("ROUTe:CLOSe", switches)
async def close_switches(context, channels):
    await hardware.close_switches(channels)
```

If the instrument has modules, such as the cards of a switch box, clients write `(@2(1:4))` for module 2.
`add_module_commands()` lets them give names to modules, with `ROUTe:MODule:DEFine RELAYS,2`:

```python
cards = ChannelList(modules={1: ChannelList(range(1, 9)), 2: ChannelList(range(1, 5))})
cards.add_module_commands(instrument)
```

All clients share the names, and every client can change them. They are lost when the program ends.

If the program adds the query `SOURce:VOLTage?` too, clients can ask for the limits of the `Number` with
`SOUR:VOLT? MAX` and `SOUR:VOLT? MIN`. With `Number("V", minimum=0, maximum=5, step=Step(0.1))`, they can also
send `SOUR:VOLT UP` and `DOWN`, and change the step with `SOUR:VOLT:STEP 0.5`.

Clients can get long lists of numbers faster as binary data. `add_format_commands()` lets each client choose
the format with `FORMat REAL,32`, and `Numbers` accepts lists in this format too:

```python
from lxi_host.scpi import Numbers, add_format_commands

add_format_commands(instrument)


@instrument.command("TRACe:DATA?")
async def get_trace(context):
    return context.format.encode(await hardware.read_trace())


@instrument.command("TRACe:DATA", Numbers("V", minimum=0, maximum=5))
async def set_trace(context, voltages):
    await hardware.write_trace(voltages)
```

Each `Number` can also be a calculation, such as `SOUR:VOLT (2*0.4+0.1)`. Clients can use related units, such
as `DBUV` for a `Number("V")`, and the function gets the value in V.

With `add_format_commands(instrument, data_sets=True)`, clients can send `FORMat:DINTerchange ON` to also get
the units and the time of each number:

```python
from lxi_host.scpi import DataSet, Dimension

TRACE = DataSet((Dimension("X", "S", step=1e-6), Dimension("Y", "V")), name="Trace")


@instrument.command("TRACe:DATA?")
async def get_trace(context):
    return context.format.encode(await hardware.read_trace(), TRACE)
```

A command with a `DataSetParameter()` accepts such a data set, and the function gets its `numbers` and its
`data_set`. For several curves in one answer, such as the channels of an oscilloscope, use
`context.format.encode_curves([(numbers, data_set), ...])`, and `DataSetParameter(several=True)` to read them.

With `add_unit_commands()`, clients also choose the unit of the numbers without a suffix, with `UNIT:POWer DBM`
or `UNIT:TEMPerature K`. Give it the units that apply until then:

```python
instrument.add_unit_commands("W", "CEL")


@instrument.command("MEASure:POWer?")
async def measure_power(context):
    return context.units.convert(await hardware.read_power(), "W")
```

The library converts the answer to `SOURce:POWer?` itself if there is a `SOURce:POWer` with a `Number("W")`.
`add_local_unit_command("SOURce:POWer", "DBM")` adds `SOURce:POWer:UNIT` for only this part of the instrument.

With `Instrument(identity, impedance=50)`, clients can also write a power as a voltage, such as `SOUR:POW 5 V`,
and a voltage as a power. The program can change `instrument.impedance` later.

Each client has its own `Session`, and with it its own error queue and status registers. Commands of
different clients run at the same time.

Each command waits for the end of the one before. For something that takes long, use
`background=True`. Then the client can do other things in the meantime, and wait for the end with `*OPC`,
`*OPC?` or `*WAI`:

```python
@instrument.command("INITiate", background=True)
async def sweep(context):
    await hardware.sweep()
```

If the device consists of several logical instruments, such as the channels of a power supply, clients can
select one with `INSTrument CH2`. The commands after it are for this one:

```python
channels = LogicalInstruments(instrument, ["CH1", "CH2"])


@instrument.command("SOURce:CURRent", Number("A", minimum=0, maximum=1))
async def set_current(context, current):
    await hardware.set_current(channels.get_selected(context), current)
```

`TriggerModel` adds `INITiate`, `ABORt`, `*TRG` and the settings in `TRIGger` and `ARM`, such as
`TRIGger:SOURce`, `:COUNt` and `:DELay`. It calls a function of the program for each trigger:

```python
model = TriggerModel(instrument, hardware.measure, sources=["EXTernal"])
...
model.notify("EXTernal")  # the hardware has seen a trigger
```

Commands with `protected=True` need a password, which the client sends with `SYSTem:PASSword "secret"`:

```python
instrument.add_password_commands(check_password)


@instrument.command("CALibration:OFFSet", Number("V"), protected=True)
async def set_offset(context, offset):
    await hardware.set_offset(offset)
```

Binary data is a `Block` as a parameter, and `bytes` as an answer. Clients send it as `#15Hello`, where 5
is the length and 1 the number of digits in it.

After `instrument.add_lock_commands()`, a client can lock the instrument with `SYSTem:LOCK:REQuest?`.
Then the other clients can only use queries, until the client sends `SYSTem:LOCK:RELease` or disconnects.
Use `ignores_lock=True` for a command that must always work, such as one that switches the output off:

```python
@instrument.command("ABORt", ignores_lock=True)
async def abort(context):
    await hardware.switch_off()
```

`add_memory_commands()` lets clients save settings with `*SAV 1`, restore them with `*RCL 1`, and read all
of them at once with `*LRN?`. Each setting needs a command and a query. They are restored in this order:

```python
instrument.add_memory_commands(["SOURce:VOLTage", "OUTPut"], count=10)
```

`instrument.add_clock_commands()` adds `SYSTem:DATE?`, `SYSTem:TIME?` and `SYSTem:TZONe`. With `set_time`, a
coroutine function that gets a `datetime`, clients can also set the clock.

`Timer(instrument)` adds a timer in seconds that clients start with `SYSTem:TIME:TIMer ON`. The program can read
its `value`, for example for the time of a measurement.

The library answers `*IDN?`, `*CLS`, `*ESE`, `*ESR?`, `*SRE`, `*STB?`, `*OPC`, `*WAI`, the commands for
macros (`*DMC`, `*EMC` and others), the `SYSTem:ERRor` and `SYSTem:HELP` commands, `SYSTem:VERSion?` and
the `STATus` commands itself. IEEE 488.2 also requires `*RST`
and `*TST?`. What they do depends on the instrument, so the program has to add them.

The program sets what clients see in `STATus:OPERation` and `STATus:QUEStionable`:

```python
from lxi_host.scpi import Questionable

instrument.questionable.set(Questionable.TEMPERATURE, sensor.is_too_hot)
```

A register of its own can tell clients the details, here in `STATus:QUEStionable:VOLTage`. Its bits have
the meaning that the program gives them:

```python
OVERLOAD = 1

voltage = instrument.add_status_register(Questionable.VOLTAGE)
voltage.set(OVERLOAD, hardware.is_overloaded)
```

HiSLIP and VXI-11 clients that have enabled it with `*SRE` get a service request (SRQ) when their
status changes.

`TcpServer` makes the instrument reachable over the network:

```python
from lxi_host.scpi import TcpServer

server = TcpServer(instrument, port=5025)
await server.start()
...
await server.close()
```

A message ends with a newline. Without a login, `context.user` is `None`. A program can run several
servers, each with its own instrument and port. Up to 64 clients can connect at the same time, which
`max_clients` changes.

All servers listen on every address of the computer. `host` restricts them to one address, or to
several, such as `host=["192.168.1.2", "::1"]`.

With a certificate, the server only accepts encrypted connections (TLS):

```python
server = TcpServer(instrument, port=5026, certificate=Path("device.crt"), key=Path("device.key"))
```

After the files have changed, `server.reload_certificate()` uses them for new connections.

`HislipServer` does the same with HiSLIP, the protocol behind VISA addresses such as
`TCPIP::192.168.1.2::hislip0::INSTR`. One server can offer several instruments:

```python
from lxi_host.hislip import HislipServer

server = HislipServer({"hislip0": instrument, "hislip1": other_instrument})
await server.start()
```

With a certificate, clients can encrypt the connection (HiSLIP 2.0), and then log in. The program
checks the password:

```python
async def check_password(user, password):
    return await accounts.verify(user, password)


server = HislipServer(
    {"hislip0": instrument},
    certificate=Path("device.crt"),
    key=Path("device.key"),
    check_password=check_password,
)
```

After the files have changed, `server.reload_certificate()` uses them for new clients.

With SCRAM, clients prove that they know the password without sending it. The program stores keys
instead of the password, and looks them up:

```python
from lxi_host.hislip import ScramKeys

keys["alice"] = ScramKeys.from_password("password")


async def find_scram_keys(user):
    return keys.get(user)
```

`HislipServer` takes this function as `find_scram_keys`, together with `check_password` or alone.
`ScramKeys.from_salted_password()` uses hashes that exist already, such as those of Django.

Clients can also log in with a certificate of their own, which works with `TcpServer` too:

```python
from lxi_host.client_certificates import ClientCertificates

server = TcpServer(
    instrument,
    port=5026,
    certificate=Path("device.crt"),
    key=Path("device.key"),
    client_certificates=ClientCertificates(Path("trusted.crt")),
)
```

`trusted.crt` has the authorities that sign the certificates of the clients, or single certificates.
The common name in the certificate is the user name. A function given as `find_user` can decide
differently.

`context.user` is then the name of the user, or `None` for all others. `require_login=True` keeps out
those others, and `require_encryption=True` only those without encryption.

A HiSLIP client can lock an instrument. This keeps out the other clients of the same server, but not
those of a `TcpServer`.

`Vxi11Server` is for older clients that use VXI-11, with addresses such as
`TCPIP::192.168.1.2::inst0::INSTR`:

```python
from lxi_host.vxi11 import Vxi11Server

server = Vxi11Server({"inst0": instrument})
await server.start()
```

Its clients find the port with the port mapper on port 111, which the server brings along. On Linux,
the program needs the right to use this port, and `rpcbind` must not be running. VXI-11 has neither
encryption nor a login. Its locks keep out only other VXI-11 clients.

A command that is running is never cut off by its client, neither by a lost connection nor by a
device clear. A device clear only drops the commands that have not started yet.

### Measured data with timestamps

With IEEE 1588, clients can get the time of each measurement too:

```python
from lxi_host.timestamps import measure


@instrument.command("MEASure:TIMed:VOLTage?")
async def measure_voltage_with_time(context):
    return await measure(hardware.measure_voltage, clock)
```

The answer is the value, a comma and the time in seconds. `clock()` returns the time of IEEE 1588 in
nanoseconds. If the hardware knows the time itself, return `Timestamped(value, time)` instead.
`TimeSeries` is for values at regular intervals. LXI requires that the documentation of the device says
how exact the times are.

## Discovery

`Announcement` announces the services of the device on the network. If another device already uses a
name, or takes it later, the device gets another one, such as "Maker Model 1 (2)". LXI wants it to
use the new names again after a restart, so the program stores them, for example in a file:

```python
import json
from pathlib import Path

from lxi_host.discovery import Announcement, Service, identity_entries

NAMES = Path("names.json")


def load_names():
    if NAMES.exists():
        return json.loads(NAMES.read_text(encoding="utf-8"))
    return ["Maker Model 1", "model-1"]


async def save_names(service_name, hostname):
    # The old file stays complete if the power fails while the new one is written
    new_file = NAMES.with_suffix(".new")
    new_file.write_text(json.dumps([service_name, hostname]), encoding="utf-8")
    new_file.replace(NAMES)


entries = identity_entries("Maker", "Model 1", "42", "1.0")
services = [Service("_lxi._tcp", 443, entries), Service("_http._tcp", 443)]
service_name, hostname = load_names()
announcement = Announcement(
    service_name, hostname, ["192.168.1.2"], services, save_names=save_names
)
await announcement.start()
...
await announcement.close()
```

A network reset (LCI) has to restore the default names, so delete the file then.

## Events

LXI devices tell each other over the network that something has happened, for example to trigger a
measurement. `EventReceiver` calls a function when that happens:

```python
from lxi_host.events import EventReceiver


async def trigger(message):
    if message.is_true:
        await hardware.trigger()


events = EventReceiver(domain=0, clock=clock, log=log)
events.on("LAN0", trigger)
await events.start()
...
await events.close()
```

The receiver listens on port 5044, over UDP multicast and TCP. An event can have a time in the future.
With a `clock`, the function is called at this time, otherwise at once. The `clock` and the `log` are
the ones of the [event log](#event-log), and both are optional.

`EventSender` tells other devices about events:

```python
from lxi_host.events import EventSender

sender = EventSender(domain=0, clock=clock, log=log)
sender.set_output("OperationComplete", "ALL/LAN1, 192.168.1.2")
await sender.start()
...
sender.send("OperationComplete", True)
...
await sender.close()
```

Here, all devices get the event as `LAN1` over UDP multicast, and the device 192.168.1.2 gets it over
TCP with its own name. If the device also has a receiver, use `EventReceiver(sender=sender)`, so that it
ignores its own events. LXI requires that users can set the domain and the outputs.

### Trigger bus

If the hardware has the wired trigger bus of LXI, the program connects it to the library:

```python
from lxi_host.trigger_bus import ChannelSettings, TriggerBus


class Hardware:
    async def configure(self, channel, settings):
        await hardware.configure_channel(channel, settings)

    def drive(self, channel, is_on):
        hardware.set_channel(channel, is_on)


bus = TriggerBus(Hardware(), log=log)
await bus.start()
await bus.configure(0, ChannelSettings(is_input=True))
await bus.configure(1, ChannelSettings(is_output=True, is_wired_or=True))
bus.on(0, trigger)
bus.send(1, True)
```

When the hardware notices a change of a channel, the program calls `bus.receive(0, True)`. With
`EventSender(trigger_bus=bus)`, outputs such as `/LXI1` send events to the bus. Exact signals have to be
connected in the hardware, because Python can be late by some milliseconds.

### Identification

LXI requires that the identification document lists what the device has, for example with
`ExtendedFunction("LXI Event Messaging", "1.0")`. The other names are `LXI Event Log`,
`LXI Wired Trigger Bus`, `LXI Clock Synchronization` and `LXI Timestamped Data`, all with the version
1.0. A device with events also needs `Identification(lxi_domain=events.domain)`.

### Security

Events have neither encryption nor a login. If they are on, report the device as unsecure
(`other_unsecure_protocols_enabled`).

## Event log

`EventLog` keeps the last events of the device, until a client reads them:

```python
from lxi_host.event_log import EventLog

log = EventLog(clock)
log.add("The measurement has started")


@instrument.command("SYSTem:EVENtlog[:NEXT]?")
async def read_log(context):
    # One entry after the other, and an empty string after the last one
    return "'{}'".format("".join(log.read(1)).replace("'", "''"))
```

`clock()` returns the time of IEEE 1588 in nanoseconds. Without a clock, all times in the log are 0.
`log.is_enabled`, `log.is_overwriting` and `log.clear()` control the log. LXI requires that clients can
use them too.

## Development

CI tests Linux and Windows.

    python -m pip install --require-hashes --only-binary :all: -r requirements-dev.txt
    python -m pip install --no-deps --no-build-isolation -e .
    pre-commit install
    pytest --cov

`pre-commit install` checks the style and the types before each commit. `pre-commit run --all-files`
does the same for all files, and so does CI.

CI also runs the LXI validator against the example device in `tests/conformance`. `known-faults.txt`
there lists what this device does not do yet.

`requirements-dev.txt` pins every library, with hashes, for development and CI. A program that uses
this package should pin its libraries in the same way. After a change of the dependencies in
`pyproject.toml`, or to get newer versions, write the file again with [uv](https://docs.astral.sh/uv/):

    uv pip compile pyproject.toml --extra certificates --extra web --extra http2 --group build --group lint --group test --universal --python-version 3.13 --generate-hashes --upgrade -o requirements-dev.txt

### Release

Publish a GitHub release with a new tag, for example `0.1.0`. CI then tests the package and uploads it
to [PyPI](https://pypi.org/project/lxi-host/). The tag is the version. Each commit on `master` goes to
[TestPyPI](https://test.pypi.org/project/lxi-host/) as a development version.

Both need a [trusted publisher](https://docs.pypi.org/trusted-publishers/) for this repository, with the
workflow `publish-pypi.yml` and the environment `pypi`, or `publish-test-pypi.yml` and `testpypi`.

## Specifications

- [LXI specifications](https://public.lxistandard.org/specifications.html)
- [IVI specifications](https://www.ivifoundation.org/specifications/default.html): HiSLIP (IVI-6.1),
  SASL mechanisms (IVI-6.5) and SCPI-99

## Licence

GPL-3.0-or-later, see [LICENSE](LICENSE).
