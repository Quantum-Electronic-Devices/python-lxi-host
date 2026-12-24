import asyncio
import contextlib
import struct
from collections.abc import AsyncIterator
from typing import override

import pytest

from lxi_host.vxi11.port_mapper import PortMapper
from lxi_host.vxi11.rpc import Arguments, RpcError, pack_opaque, pack_record

PROGRAMS = {(395183, 1): 1234}
ASK_PORT = (395183, 1, 6, 0)
MAPPER = (100000, 2)


def pack(*values: int) -> bytes:
    return struct.pack(f">{len(values)}I", *values)


def call(
    procedure: int,
    *arguments: int,
    program: tuple[int, int] = MAPPER,
    rpc_version: int = 2,
    message_type: int = 0,
) -> bytes:
    # The number 7 comes back in the reply. The client gives a name of three bytes.
    credentials = pack(1) + pack_opaque(b"abc") + pack(0, 0)
    header = pack(7, message_type, rpc_version, *program, procedure)
    return header + credentials + pack(*arguments)


def reply(*values: int, status: int = 0) -> bytes:
    return pack(7, 1, 0, 0, 0, status, *values)


@contextlib.asynccontextmanager
async def running(
    programs: dict[tuple[int, int], int] = PROGRAMS,
) -> AsyncIterator[PortMapper]:
    server = PortMapper(programs, "127.0.0.1", 0)
    await server.start()
    try:
        yield server
    finally:
        await server.close()


async def ask(server: PortMapper, *records: bytes) -> bytes:
    """Send records over TCP, and return all that comes back until the server is done."""
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    writer.write(b"".join(records))
    writer.write_eof()
    async with asyncio.timeout(5):
        answer = await reader.read()
    writer.close()
    return answer


class Client(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.replies: asyncio.Queue[bytes] = asyncio.Queue()

    @override
    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.replies.put_nowait(data)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (call(0), reply()),
        (call(3, *ASK_PORT), reply(1234)),
        (call(3, 395183, 1, 17, 0), reply(0)),
        (call(3, 395184, 1, 6, 0), reply(0)),
        (call(3, 395183), reply(status=4)),
        (call(4), reply(1, 395183, 1, 6, 1234, 0)),
        (call(5, 395183, 1, 0, 0), reply(1234, 0)),
        (call(5, 395183, 1, 10, 0), reply(status=3)),
        (call(5, 395184, 1, 0, 0), reply(status=3)),
        (call(1, *ASK_PORT), reply(status=3)),
        (call(0, program=(100001, 2)), reply(status=1)),
        (call(0, program=(100000, 3)), reply(2, 2, status=2)),
    ],
)
def test_tcp(message: bytes, expected: bytes) -> None:
    async def run() -> None:
        async with running() as server:
            assert await ask(server, pack_record(message)) == pack_record(expected)

    asyncio.run(run())


def test_fragments_and_several_calls() -> None:
    message = call(3, *ASK_PORT)
    fragments = pack(10) + message[:10] + pack_record(message[10:])

    async def run() -> None:
        async with running() as server:
            answer = await ask(server, fragments, pack_record(call(0)))
            assert answer == pack_record(reply(1234)) + pack_record(reply())

    asyncio.run(run())


@pytest.mark.parametrize(
    "data",
    [
        b"",
        pack(100) + b"cut off",
        pack(1 << 31 | 1025),
        pack_record(b"short"),
        pack_record(call(0, rpc_version=3)),
        pack_record(call(0, message_type=1)),
    ],
)
def test_malformed_tcp(data: bytes) -> None:
    async def run() -> None:
        async with running() as server:
            assert await ask(server, data) == b""

    asyncio.run(run())


def test_udp() -> None:
    async def run() -> None:
        async with running() as server:
            transport, client = await asyncio.get_running_loop().create_datagram_endpoint(
                Client, remote_addr=("127.0.0.1", server.udp_port)
            )
            # None of these gets an answer
            transport.sendto(b"short")
            transport.sendto(call(4))
            transport.sendto(call(5, 395184, 1, 0, 0))
            transport.sendto(call(3, *ASK_PORT))
            async with asyncio.timeout(5):
                assert await client.replies.get() == reply(1234)
            transport.sendto(call(5, 395183, 1, 0, 0))
            async with asyncio.timeout(5):
                assert await client.replies.get() == reply(1234, 0)
            transport.close()

    asyncio.run(run())


def test_programs_can_change() -> None:
    programs: dict[tuple[int, int], int] = {}

    async def run() -> None:
        async with running(programs) as server:
            message = pack_record(call(3, *ASK_PORT))
            assert await ask(server, message) == pack_record(reply(0))
            programs[395183, 1] = 5
            assert await ask(server, message) == pack_record(reply(5))

    asyncio.run(run())


def test_udp_port_in_use(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(*args: object, **options: object) -> None:
        raise OSError("The port is in use")

    async def run() -> None:
        monkeypatch.setattr(asyncio.get_running_loop(), "create_datagram_endpoint", fail)
        server = PortMapper(PROGRAMS, "127.0.0.1", 0)
        with pytest.raises(OSError, match="in use"):
            await server.start()
        # It does not listen on the TCP port either
        assert server.port == 0
        assert server.udp_port == 0

    asyncio.run(run())


def test_arguments() -> None:
    arguments = Arguments(pack(1, 0) + b"\xff\xff\xff\xfe" + pack_opaque(b"abcde") + pack(9))
    assert arguments.boolean() is True
    assert arguments.boolean() is False
    assert arguments.signed() == -2
    assert arguments.opaque() == b"abcde"
    assert arguments.unsigned() == 9
    with pytest.raises(RpcError):
        arguments.unsigned()


def test_several_addresses(addresses: list[str]) -> None:
    async def run() -> None:
        server = PortMapper(PROGRAMS, addresses, 0)
        await server.start()
        try:
            for host in addresses:
                transport, client = await asyncio.get_running_loop().create_datagram_endpoint(
                    Client, remote_addr=(host, server.udp_port)
                )
                transport.sendto(call(3, *ASK_PORT))
                async with asyncio.timeout(5):
                    assert await client.replies.get() == reply(1234)
                transport.close()
        finally:
            await server.close()

    asyncio.run(run())
