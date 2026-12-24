import asyncio
import functools
import ipaddress
import socket
import sys
from collections.abc import Callable, Coroutine
from typing import Never, TypedDict, Unpack, cast

import ifaddr
import pytest
from ports import find_port

from lxi_host.clock import Clock, wait_until
from lxi_host.event_log import EventLog
from lxi_host.events import DataField, EventMessage, EventReceiver, _multicast, receiver
from lxi_host.events._multicast import GROUP_IPV4, GROUP_IPV6, find_interfaces

SECOND = 10**9
NOW = 1_700_000_000 * SECOND
LOCAL = "127.0.0.1"


def run[**P](test: Callable[P, Coroutine[object, object, None]]) -> Callable[P, None]:
    @functools.wraps(test)
    def run_test(*args: P.args, **kwargs: P.kwargs) -> None:
        asyncio.run(test(*args, **kwargs))

    return run_test


class Recorder:
    def __init__(self) -> None:
        self.messages: list[EventMessage] = []
        self._news = asyncio.Event()

    async def __call__(self, message: EventMessage) -> None:
        self.messages.append(message)
        self._news.set()

    async def wait(self, count: int = 1) -> list[EventMessage]:
        async with asyncio.timeout(5):
            while len(self.messages) < count:
                self._news.clear()
                await self._news.wait()
        return self.messages


class Options(TypedDict, total=False):
    domain: int
    clock: Clock
    log: EventLog
    data_kinds: list[int]


async def start(
    names: tuple[str, ...] = ("LAN0",), **options: Unpack[Options]
) -> tuple[EventReceiver, Recorder]:
    events = EventReceiver([LOCAL], find_port(LOCAL), **options)
    recorder = Recorder()
    for name in names:
        events.on(name, recorder)
    await events.start()
    return events, recorder


async def send(events: EventReceiver, *messages: EventMessage | bytes) -> None:
    """Send all of them and return after the receiver has closed the connection."""
    reader, writer = await asyncio.open_connection(LOCAL, events.port)
    for message in messages:
        writer.write(message if isinstance(message, bytes) else message.to_bytes())
    writer.write_eof()
    assert await asyncio.wait_for(reader.read(), 5) == b""
    writer.close()
    await writer.wait_closed()


def multicast(data: bytes, port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(LOCAL))
        sock.sendto(data, (GROUP_IPV4, port))


@run
async def test_tcp() -> None:
    events, recorder = await start(names=("LAN0", "LAN1"))
    first = EventMessage("LAN0", data=[DataField(-1, b"x"), DataField(-3, b"\1")])
    second = EventMessage("LAN1")
    await send(events, first, second)
    messages = await recorder.wait(2)
    assert [message.to_bytes() for message in messages] == [first.to_bytes(), second.to_bytes()]
    await events.close()


@run
async def test_multicast() -> None:
    log = EventLog()
    events, recorder = await start(log=log)
    multicast(b"something else", events.port)
    multicast(EventMessage("LAN0").to_bytes(), events.port)
    assert await recorder.wait() == [EventMessage("LAN0")]
    assert log.read() == ["0.000000000 Received LAN0 on from 127.0.0.1 (UDP)"]
    await events.close()


@run
async def test_ignored_messages() -> None:
    log = EventLog()
    events, recorder = await start(domain=1, log=log, data_kinds=[5])
    removed = Recorder()
    events.on("LAN2", removed)
    events.remove("LAN2")
    await send(
        events,
        EventMessage("LAN0", domain=0),
        EventMessage("LAN1", domain=1),
        EventMessage("LAN2", domain=1),
        EventMessage("", domain=1, is_stateless=True),
        EventMessage("LAN0", domain=1, is_error=True),
        EventMessage("LAN0", domain=1, is_acknowledgement=True),
        EventMessage("LAN0", domain=1, data=[DataField(4, b"x")]),
        EventMessage("LAN0", domain=1, data=[DataField(5, b"x")], time=NOW, is_true=False),
    )
    assert [message.data[0].kind for message in await recorder.wait()] == [5]
    assert removed.messages == []
    texts = [entry.split(" ", 2)[2].removesuffix(" from 127.0.0.1 (TCP)") for entry in log.read()]
    assert texts == [
        "LAN1 on",
        "LAN2 on",
        "null event",
        "LAN0 on (error)",
        "LAN0 on (acknowledgement)",
        "LAN0 on",
        "LAN0 off at 1700000000.000000000",
    ]
    await events.close()


@run
async def test_missing_event_is_added() -> None:
    events, recorder = await start()
    states = [False, True, True, False, False]
    await send(events, *(EventMessage("LAN0", is_true=state) for state in states))
    messages = await recorder.wait(7)
    assert [message.is_true for message in messages] == [
        False,
        True,
        False,
        True,
        False,
        True,
        False,
    ]
    await events.close()


@run
async def test_stateless_event() -> None:
    events, recorder = await start()
    await send(events, *[EventMessage("LAN0", is_stateless=True)] * 2)
    assert len(await recorder.wait(2)) == 2
    await events.close()


@run
async def test_time() -> None:
    now = NOW
    events, recorder = await start(clock=lambda: now)
    late = Recorder()
    events.on("LAN1", late, ignores_late=True)
    events.on("LAN2", late, ignores_late=True, delay=-10)
    events.on("LAN3", late, ignores_late=True, delay=10)
    await send(
        events,
        EventMessage("LAN0"),
        EventMessage("LAN0", time=NOW + SECOND // 5, is_true=False),
        EventMessage("LAN1", time=NOW - 1),
        EventMessage("LAN2", time=NOW + 9),
        EventMessage("LAN3", time=NOW - 10),
    )
    assert [message.time for message in await recorder.wait()] == [NOW]
    assert [message.name for message in await late.wait()] == ["LAN3"]
    await asyncio.sleep(0.05)
    assert len(recorder.messages) == 1
    now += SECOND
    assert (await recorder.wait(2))[1].is_true is False
    await events.close()


@run
async def test_delay_without_a_clock() -> None:
    events, recorder = await start()
    events.on("LAN0", recorder, delay=SECOND // 10)
    begin = asyncio.get_running_loop().time()
    await send(events, EventMessage("LAN0", time=NOW))
    await recorder.wait()
    assert asyncio.get_running_loop().time() - begin >= 0.09
    await events.close()


@run
async def test_response_that_fails(caplog: pytest.LogCaptureFixture) -> None:
    events, recorder = await start()

    async def fail(_: EventMessage) -> None:
        raise RuntimeError("broken")

    events.on("LAN1", fail)
    await send(events, EventMessage("LAN1"), EventMessage("LAN0"))
    await recorder.wait()
    assert "The response to the event LAN1 on failed" in caplog.text
    await events.close()


@run
async def test_too_many_waiting_events(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(receiver, "_MAX_WAITING", 1)
    events, recorder = await start(clock=lambda: NOW)
    await send(events, *[EventMessage("LAN0", time=NOW + SECOND)] * 2)
    assert "Too many events are waiting" in caplog.text
    await events.close()
    assert recorder.messages == []


@pytest.mark.parametrize(
    "octets",
    [b"GET / HTTP/1.1\r\nHost: something.example\r\n\r\n", b"LXI" + b"\0" * 35 + b"\xff\xff\0" * 9],
)
@run
async def test_something_else_over_tcp(octets: bytes) -> None:
    events, recorder = await start()
    await send(events, octets, EventMessage("LAN0"))
    assert recorder.messages == []
    await events.close()


@run
async def test_message_that_is_too_long(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    monkeypatch.setattr(receiver, "_MAX_MESSAGE_SIZE", 50)
    events, recorder = await start()
    await send(events, EventMessage("LAN0", data=[DataField(-1, b"x" * 20)]))
    assert "too long" in caplog.text
    assert recorder.messages == []
    await events.close()


@run
async def test_too_many_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(receiver, "_MAX_CONNECTIONS", 0)
    events, recorder = await start()
    await send(events)
    assert recorder.messages == []
    await events.close()


@run
async def test_start_that_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: list[str]) -> Never:
        raise OSError("no network")

    monkeypatch.setattr(receiver, "find_interfaces", fail)
    events = EventReceiver([LOCAL], 0)
    with pytest.raises(OSError, match="no network"):
        await events.start()
    monkeypatch.undo()
    await events.start()
    await events.close()


def test_all_interfaces() -> None:
    addresses = [interface.address for interface in find_interfaces(None)]
    assert LOCAL in addresses
    assert all(ipaddress.ip_address(address) for address in addresses)


class FakeSocket:
    def __init__(self, family: socket.AddressFamily, _: socket.SocketKind) -> None:
        self.family = family
        self.options: list[tuple[int, bytes | int]] = []

    def setblocking(self, _: bool) -> None:
        pass

    def bind(self, address: tuple[int | str, ...]) -> None:
        self.address = address

    def setsockopt(self, level: int, _: int, value: bytes | int) -> None:
        self.options.append((level, value))


@pytest.mark.parametrize(
    ("platform", "ipv4", "ipv6"),
    [
        ("linux", GROUP_IPV4, GROUP_IPV6),
        ("darwin", GROUP_IPV4, GROUP_IPV6),
        ("win32", LOCAL, "::1"),
    ],
)
def test_sockets_of_the_platforms(
    monkeypatch: pytest.MonkeyPatch, platform: str, ipv4: str, ipv6: str
) -> None:
    """Not all computers that run the tests have IPv6, so there is no real socket."""
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(socket, "socket", FakeSocket)
    if platform == "win32":
        monkeypatch.delattr(socket, "SO_REUSEPORT", raising=False)
    interfaces = [_multicast.Interface(LOCAL, 0), _multicast.Interface("::1", 3)]
    sockets = _multicast.open_receivers(interfaces, 5044)
    first, second = cast("list[FakeSocket]", sockets)
    assert (first.family, first.address) == (socket.AF_INET, (ipv4, 5044))
    assert (second.family, second.address) == (socket.AF_INET6, (ipv6, 5044, 0, 3))
    group = ipaddress.ip_address(GROUP_IPV6).packed + (3).to_bytes(4, sys.byteorder)
    assert (socket.IPPROTO_IPV6, group) in second.options
    # Only Linux needs to be told to keep other interfaces out
    assert ((socket.IPPROTO_IPV6, 0) in second.options) == (platform == "linux")
    assert ((socket.IPPROTO_IP, 0) in first.options) == (platform == "linux")


def test_link_local_address(monkeypatch: pytest.MonkeyPatch) -> None:
    ips = [ifaddr.IP(("fe80::1", 0, 3), 64, "eth0"), ifaddr.IP(("2001:db8::1", 0, 0), 64, "eth0")]
    adapters = [ifaddr.Adapter("eth0", "eth0", ips, index=3)]
    monkeypatch.setattr(ifaddr, "get_adapters", lambda: adapters)
    assert find_interfaces(["fe80::1%eth0"]) == [_multicast.Interface("fe80::1", 3)]
    assert find_interfaces(["2001:db8::1"]) == [_multicast.Interface("2001:db8::1", 3)]
    assert find_interfaces(None) == [_multicast.Interface("fe80::1", 3)]
    assert find_interfaces(["192.0.2.1"]) == []


@run
async def test_interface_without_multicast(caplog: pytest.LogCaptureFixture) -> None:
    interface = _multicast.Interface("192.0.2.77", 0)
    assert _multicast.open_receivers([interface], 5044) == []
    assert "No events over multicast on 192.0.2.77" in caplog.text


@run
async def test_wait_until() -> None:
    times = iter([0, SECOND // 100, SECOND])
    await wait_until(lambda: next(times), SECOND // 50)
    assert list(times) == []
