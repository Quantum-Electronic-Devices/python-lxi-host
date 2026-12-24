import asyncio
import socket
from collections.abc import Container

import pytest

from lxi_host._server import StreamServer

HOSTS = ["127.0.0.1", "localhost"]


class Sockets:
    """Stands for the sockets of a computer with two addresses, so that the ports are known."""

    def __init__(self, free_ports: list[int] | range, used_ports: Container[int] = ()) -> None:
        self.free_ports = iter(free_ports)
        self.used_ports = used_ports
        self.bound: list[Server] = []

    async def start_server(
        self, _: object, hosts: list[str], port: int, **kwargs: bool | int | None
    ) -> "Server":
        assert not kwargs["start_serving"]
        if port in self.used_ports:
            raise OSError("in use")
        server = Server([port or next(self.free_ports) for _ in hosts])
        self.bound.append(server)
        return server


class Server:
    def __init__(self, ports: list[int]) -> None:
        self.sockets = [Socket(port) for port in ports]
        self.is_open = True
        self.is_serving = False

    def close(self) -> None:
        self.is_open = False

    async def wait_closed(self) -> None:
        pass

    async def start_serving(self) -> None:
        self.is_serving = True


class Socket:
    def __init__(self, port: int) -> None:
        self.port = port

    def getsockname(self) -> tuple[str, int]:
        return ("", self.port)


def test_all_addresses_have_the_same_port(monkeypatch: pytest.MonkeyPatch) -> None:
    sockets = Sockets([1001, 1002])
    monkeypatch.setattr(asyncio, "start_server", sockets.start_server)
    server = StreamServer(HOSTS, 0)
    asyncio.run(server.start())
    first, second = sockets.bound
    assert not first.is_open
    assert second.is_serving
    assert {sock.port for sock in second.sockets} == {server.port}


def test_port_that_is_in_use_on_one_address(monkeypatch: pytest.MonkeyPatch) -> None:
    sockets = Sockets([1001, 1002, 1003, 1004], used_ports={1001, 1002})
    monkeypatch.setattr(asyncio, "start_server", sockets.start_server)
    server = StreamServer(HOSTS, 0)
    asyncio.run(server.start())
    assert server.port in (1003, 1004)
    assert [bound.is_open for bound in sockets.bound] == [False, False, True]


def test_no_port_that_is_free_everywhere(monkeypatch: pytest.MonkeyPatch) -> None:
    sockets = Sockets(range(1000, 2000), used_ports=range(1000, 2000))
    monkeypatch.setattr(asyncio, "start_server", sockets.start_server)
    with pytest.raises(OSError, match="no port that is free on all"):
        asyncio.run(StreamServer(HOSTS, 0).start())
    assert not any(bound.is_open for bound in sockets.bound)


def test_real_sockets() -> None:
    """Without a host, there is one socket for IPv4, and one for IPv6 if the computer has it."""

    async def run() -> None:
        server = StreamServer(None, 0)
        await server.start()
        with socket.create_connection(("127.0.0.1", server.port), timeout=5):
            pass
        await server.close()

    asyncio.run(run())
