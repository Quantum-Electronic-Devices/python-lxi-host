import asyncio
import functools
import socket
from collections.abc import Callable, Coroutine
from typing import Never, Protocol, cast

import pytest
from ports import find_port

from lxi_host.event_log import EventLog
from lxi_host.events import DataField, EventMessage, EventReceiver, EventSender, sender
from lxi_host.events._multicast import Interface, open_sender
from lxi_host.events.destinations import Destination, parse_destinations

LOCAL = "127.0.0.1"
NOW = 1_700_000_000 * 10**9


def run[**P](test: Callable[P, Coroutine[object, object, None]]) -> Callable[P, None]:
    @functools.wraps(test)
    def run_test(*args: P.args, **kwargs: P.kwargs) -> None:
        asyncio.run(test(*args, **kwargs))

    return run_test


class Call[R](Protocol):
    def __call__(self, *args: object) -> R: ...


class Device:
    """Another device that gets the events, and what it got."""

    def __init__(self, own: EventSender | None = None) -> None:
        self.receiver = EventReceiver([LOCAL], find_port(LOCAL), sender=own)
        self.messages: list[EventMessage] = []
        for name in ("LAN0", "LAN1", "Settling", "Something"):
            self.receiver.on(name, self._record)

    async def __aenter__(self) -> "Device":
        await self.receiver.start()
        self.port = self.receiver.port
        return self

    async def __aexit__(self, *_: None) -> None:
        await self.receiver.close()

    async def _record(self, message: EventMessage) -> None:
        self.messages.append(message)

    async def wait(self, count: int = 1) -> list[EventMessage]:
        await wait_for(lambda: len(self.messages) >= count)
        return self.messages


async def wait_for(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.005)


async def connect(events: EventSender, count: int = 1) -> None:
    await wait_for(
        lambda: sum(c._writer is not None for c in events._connections.values()) == count
    )


@run
async def test_multicast() -> None:
    log = EventLog()
    async with Device() as device:
        events = EventSender([LOCAL], domain=3, log=log, clock=lambda: NOW)
        device.receiver.domain = 3
        events.set_output("Settling", f"ALL:{device.port}/LAN0")
        await events.start()
        events.send("Settling")
        events.send("Settling", False, time=NOW + 1, data=[DataField(-1, b"x")])
        first, second = await device.wait(2)
        assert (first.name, first.is_true, first.is_stateless) == ("LAN0", True, False)
        assert (first.sequence, second.sequence) == (0, 1)
        assert (first.time, second.time) == (NOW, NOW + 1)
        assert second.data == (DataField(-1, b"x"),)
        assert log.read(1) == ["0.000000000 Sent LAN0 on at 1700000000.000000000 to ALL"]
        await events.close()


@run
async def test_tcp() -> None:
    async with Device() as device, Device() as other:
        events = EventSender([LOCAL])
        events.set_output("Settling", f"{LOCAL}:{device.port}, {LOCAL}:{other.port}/LAN1")
        events.set_output("Something", f"{LOCAL}:{device.port}")
        await events.start()
        await connect(events, 2)
        events.send("Settling")
        events.send("Something")
        first, second = await device.wait(2)
        assert (first.name, first.is_stateless, first.time) == ("Settling", False, None)
        assert (second.name, second.is_stateless, second.sequence) == ("Something", True, 1)
        assert [message.name for message in await other.wait()] == ["LAN1"]
        await events.close()


@run
async def test_only_one_state() -> None:
    async with Device() as device:
        events = EventSender([LOCAL])
        events.set_output("LAN0", f"ALL:{device.port}", only_state=False)
        await events.start()
        for is_true in (True, False, True, False):
            events.send("LAN0", is_true)
        # The receiver adds the state that is missing
        messages = await device.wait(3)
        assert [message.is_true for message in messages] == [False, True, False]
        await events.close()


@run
async def test_own_events_are_ignored() -> None:
    events = EventSender([LOCAL])
    async with Device(events) as device, Device() as other:
        await events.start()
        events.set_output("LAN0", f"ALL:{device.port}, ALL:{other.port}")
        events.send("LAN0")
        await other.wait()
        assert device.messages == []
        await events.close()


@run
async def test_connection_that_is_lost(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(sender, "_RETRY_DELAYS", (0.01,))
    caplog.set_level("INFO")
    log = EventLog()
    events = EventSender([LOCAL], log=log)
    async with Device() as device:
        await events.start()
        events.set_output("LAN0", f"{LOCAL}:{device.port}")
        await connect(events)
    await wait_for(lambda: "No connection for events" in caplog.text)
    events.send("LAN0")
    assert log.read() == [f"0.000000000 Could not send LAN0 on to {LOCAL}"]
    device = Device()
    device.receiver._server._port = events._outputs["LAN0"].destinations[0].port
    async with device:
        await connect(events)
        events.send("LAN0")
        assert [message.sequence for message in await device.wait()] == [0]
        await events.close()


@run
async def test_outputs_that_are_removed() -> None:
    async with Device() as device:
        events = EventSender([LOCAL])
        await events.start()
        events.set_output("LAN0", f"{LOCAL}:{device.port}")
        await connect(events)
        assert len(device.receiver._server._connections) == 1
        events.remove_output("LAN0")
        await wait_for(lambda: not device.receiver._server._connections)
        events.send("LAN0")
        assert device.messages == []
        await events.close()


@run
async def test_device_that_does_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sender, "_MAX_UNSENT_BYTES", -1)
    log = EventLog()
    async with Device() as device:
        events = EventSender([LOCAL], log=log)
        events.set_output("LAN0", f"{LOCAL}:{device.port}")
        await events.start()
        await connect(events)
        events.send("LAN0")
        assert "Could not send" in log.read()[0]
        await events.close()


@run
async def test_device_that_answers() -> None:
    """LXI has no answers, but they must not end the connection."""
    received: asyncio.Queue[bytes] = asyncio.Queue()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"something")
        received.put_nowait(await reader.readexactly(4))
        writer.close()

    server = await asyncio.start_server(serve, LOCAL, 0)
    events = EventSender([LOCAL])
    events.set_output("LAN0", f"{LOCAL}:{server.sockets[0].getsockname()[1]}")
    await events.start()
    await connect(events)
    await asyncio.sleep(0.05)
    events.send("LAN0")
    assert await asyncio.wait_for(received.get(), 5) == b"LXI\0"
    await events.close()
    server.close()


@run
async def test_event_that_is_too_long() -> None:
    events = EventSender([LOCAL])
    events.set_output("LAN0")
    with pytest.raises(ValueError, match="does not fit"):
        events.send("LAN0", data=[DataField(-1, bytes(1500))])


@run
async def test_network_that_does_not_work(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Broken:
        def __getattr__(self, _: str) -> Call[tuple[str, int]]:
            def answer(*_: object) -> tuple[str, int]:
                return (LOCAL, 1)

            return answer

        def sendto(self, *_: object) -> Never:
            raise OSError("network is down")

    monkeypatch.setattr(
        sender,
        "open_sender",
        lambda _: [(Interface(LOCAL, 0), Broken()), (Interface("::1", 1), Broken())],
    )
    events = EventSender([LOCAL])
    events.set_output("LAN0")
    await events.start()
    events.send("LAN0")
    assert "Could not send the event LAN0 on to ALL" in caplog.text
    await events.close()


def test_sockets(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    class FakeSocket:
        def __init__(self, *_: socket.AddressFamily | socket.SocketKind) -> None:
            self.calls: list[tuple[object, ...]] = []

        def __getattr__(self, name: str) -> Call[None]:
            def call(*args: object) -> None:
                self.calls.append((name, *args))

            return call

    monkeypatch.setattr(socket, "socket", FakeSocket)
    ((_, sock),) = open_sender([Interface("fe80::1", 3)])
    calls = cast("FakeSocket", sock).calls
    assert ("bind", ("fe80::1", 0, 0, 3)) in calls
    assert ("setsockopt", socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, 3) in calls
    monkeypatch.undo()
    assert open_sender([Interface("192.0.2.77", 0)]) == []
    assert "No events over multicast from 192.0.2.77" in caplog.text


def test_destinations() -> None:
    assert parse_destinations("ALL, all:5050/LAN1,device.local/x,[fe80::1%eth0]:1/y,/LXI0") == [
        Destination("ALL", 5044, None),
        Destination("all", 5050, "LAN1"),
        Destination("device.local", 5044, "x"),
        Destination("fe80::1%eth0", 1, "y"),
        Destination(None, 5044, "LXI0"),
    ]
    assert [item.is_multicast for item in parse_destinations("ALL,all,192.0.2.1,/x")] == [
        True,
        True,
        False,
        False,
    ]


@pytest.mark.parametrize(
    "path",
    [
        "",
        "ALL,",
        "fe80::1",
        "ALL:0",
        "ALL:65536",
        ":5044",
        ":1/x",
        "a b",
        "a/b/c",
        "ALL/LAN0/",
        "/Ä",
    ],
)
def test_destinations_that_are_not_valid(path: str) -> None:
    with pytest.raises(ValueError, match="is not a destination|has no valid"):
        parse_destinations(path)


def test_destination_without_a_host() -> None:
    with pytest.raises(ValueError, match="has no output /LXI0"):
        EventSender().set_output("LAN0", "/LXI0")
