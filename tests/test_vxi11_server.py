import asyncio
import socket
from contextlib import asynccontextmanager

import pytest

from lxi_host.scpi import Block, Identity, Instrument, Number
from lxi_host.vxi11 import Vxi11Server
from lxi_host.vxi11.rpc import Arguments, pack_opaque, pack_record, pack_unsigned, read_record

TIMEOUT = 10
CORE = (0x0607AF, 1)
ABORT = (0x0607B0, 1)
IDENTITY = b"Maker,Model 1,42,1.0\n"

CREATE_LINK, WRITE, READ, READ_STB, TRIGGER, CLEAR, REMOTE, LOCAL, LOCK, UNLOCK = range(10, 20)
ENABLE_SRQ, DOCMD, DESTROY_LINK, CREATE_INTR, DESTROY_INTR = 20, 22, 23, 25, 26

WAIT_LOCK, END, TERMCHAR = 1, 8, 128
REASON_SIZE, REASON_CHARACTER, REASON_END = 1, 2, 4

NO_DEVICE, INVALID_LINK, INVALID_PARAMETER, NO_CHANNEL = 3, 4, 5, 6
NOT_SUPPORTED, NO_RESOURCES, LOCKED, NOT_LOCKED = 8, 9, 11, 12
IO_TIMEOUT, ABORTED, CHANNEL_EXISTS = 15, 23, 29

PATIENT = 8000
"""Milliseconds. Nothing should ever need that long."""


@pytest.fixture
def instrument():
    """An instrument with a command that takes as long as the test wants."""
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    instrument.started = asyncio.Event()
    instrument.go_on = asyncio.Event()
    instrument.voltages = []

    @instrument.command("SLOW")
    async def be_slow(context):
        instrument.started.set()
        await instrument.go_on.wait()

    @instrument.command("SLOW?")
    async def answer_slowly(context):
        await be_slow(context)
        return 1

    @instrument.command("VOLTage", Number("V"))
    async def set_voltage(context, voltage):
        assert context.user is None
        instrument.voltages.append(voltage)

    @instrument.command("*TRG")
    async def trigger(context):
        instrument.voltages.append("trigger")

    return instrument


@asynccontextmanager
async def running(instrument, **options):
    instruments = instrument if isinstance(instrument, dict) else {"inst0": instrument}
    options.setdefault("port_mapper_port", None)
    server = Vxi11Server(instruments, "127.0.0.1", **options)
    await server.start()
    try:
        async with asyncio.timeout(TIMEOUT):
            yield server
    finally:
        await server.close()


class Channel:
    """Sends calls without checks, and returns the reply after the header."""

    @classmethod
    async def open(cls, port, program=CORE):
        self = cls()
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", port)
        self.program = program
        return self

    def pack(self, procedure, arguments=b""):
        header = pack_unsigned(7, 0, 2, *self.program, procedure, 0, 0, 0, 0)
        return pack_record(header + arguments)

    def send(self, procedure, arguments=b""):
        self.writer.write(self.pack(procedure, arguments))

    async def receive(self, status=0):
        reply = await read_record(self.reader, 1 << 20)
        assert reply[:24] == pack_unsigned(7, 1, 0, 0, 0, status)
        return Arguments(reply[24:])

    async def call(self, procedure, arguments=b"", status=0):
        self.send(procedure, arguments)
        return await self.receive(status)

    async def close(self):
        self.writer.close()
        await self.writer.wait_closed()


class Client(Channel):
    @classmethod
    async def connect(cls, server, name=b"inst0", **options):
        self = await cls.open(server.port)
        assert await self.create_link(name, **options) == 0
        return self

    async def create_link(self, name=b"inst0", lock=False, lock_timeout=0):
        arguments = pack_unsigned(5, lock, lock_timeout) + pack_opaque(name)
        result = await self.call(CREATE_LINK, arguments)
        error = result.signed()
        self.link = result.signed()
        self.abort_port = result.unsigned()
        self.max_length = result.unsigned()
        return error

    def write_call(self, data, flags=END, io_timeout=PATIENT, lock_timeout=0):
        numbers = pack_unsigned(self.link, io_timeout, lock_timeout, flags)
        return self.pack(WRITE, numbers + pack_opaque(data))

    def send_write(self, *args, **options):
        self.writer.write(self.write_call(*args, **options))

    async def write(self, data, *args, **options):
        self.send_write(data, *args, **options)
        result = await self.receive()
        error = result.signed()
        assert result.unsigned() == (0 if error else len(data))
        return error

    def send_read(self, size=1000, flags=0, io_timeout=PATIENT, character=0):
        self.send(READ, pack_unsigned(self.link, size, io_timeout, 0, flags, character))

    async def receive_data(self):
        result = await self.receive()
        return result.signed(), result.signed(), result.opaque()

    async def read(self, *args, **options):
        self.send_read(*args, **options)
        return await self.receive_data()

    async def query(self, text):
        assert await self.write(text) == 0
        error, reason, data = await self.read()
        assert (error, reason) == (0, REASON_END)
        return data

    async def simple(self, procedure, flags=0, lock_timeout=0, io_timeout=PATIENT):
        arguments = pack_unsigned(self.link, flags, lock_timeout, io_timeout)
        return (await self.call(procedure, arguments)).signed()

    async def read_stb(self):
        result = await self.call(READ_STB, pack_unsigned(self.link, 0, 0, 0))
        assert result.signed() == 0
        return result.unsigned()

    async def lock(self, flags=0, lock_timeout=0):
        return (await self.call(LOCK, pack_unsigned(self.link, flags, lock_timeout))).signed()

    async def on_link(self, procedure):
        return (await self.call(procedure, pack_unsigned(self.link))).signed()

    async def abort(self):
        channel = await Channel.open(self.abort_port, ABORT)
        result = await channel.call(1, pack_unsigned(self.link))
        await channel.close()
        return result.signed()


def run(test):
    """Turn a coroutine function into a test."""

    def wrapper(instrument):
        asyncio.run(test(instrument))

    wrapper.__name__ = test.__name__
    return wrapper


@run
async def test_query(instrument):
    async with running(instrument) as server:
        client = await Client.connect(server)
        assert client.abort_port == server.abort_port
        assert client.max_length >= 1024
        assert await client.query(b"*IDN?\n") == IDENTITY
        assert await client.query(b"*IDN?") == IDENTITY
        assert await client.on_link(DESTROY_LINK) == 0
        assert await client.write(b"*IDN?") == INVALID_LINK
        await client.close()


@run
async def test_port_mapper(instrument):
    async with running(instrument, port_mapper_port=0) as server:
        channel = await Channel.open(server.port_mapper.port, (100000, 2))
        result = await channel.call(3, pack_unsigned(*CORE, 6, 0))
        assert result.unsigned() == server.port
        await channel.close()


def test_port_mapper_port_in_use(instrument):
    async def test():
        with socket.create_server(("127.0.0.1", 0)) as other:
            port = other.getsockname()[1]
            server = Vxi11Server({"inst0": instrument}, "127.0.0.1", port_mapper_port=port)
            with pytest.raises(OSError):
                await server.start()
            assert server.port == 0

    asyncio.run(test())


@run
async def test_other_programs_and_procedures(instrument):
    async with running(instrument) as server:
        client = await Client.connect(server)
        await client.call(0)
        await client.call(99, status=3)
        await client.call(WRITE, status=4)
        assert (await client.call(DOCMD)).signed() == NOT_SUPPORTED
        client.program = ABORT
        await client.call(1, status=1)
        channel = await Channel.open(server.abort_port, ABORT)
        await channel.call(0)
        await channel.call(2, status=3)
        assert (await channel.call(1, pack_unsigned(client.link ^ 1))).signed() == INVALID_LINK


@run
async def test_several_instruments(instrument):
    other = Instrument(Identity("Maker", "Model 2", "43", "1.0"))
    async with running({"inst0": instrument, "inst1": other}, max_links=3) as server:
        client = await Client.connect(server, b"")
        first = client.link
        assert await client.query(b"*IDN?") == IDENTITY
        assert await client.create_link(b"INST1") == 0
        assert await client.query(b"*IDN?") == b"Maker,Model 2,43,1.0\n"
        second = client.link
        assert await client.create_link(b"inst2") == NO_DEVICE
        assert await client.create_link() == 0
        assert await client.create_link() == NO_RESOURCES

        # The links of another connection are not for everyone
        stranger = await Channel.open(server.port)
        arguments = pack_unsigned(first)
        assert (await stranger.call(DESTROY_LINK, arguments)).signed() == INVALID_LINK
        assert (await stranger.call(UNLOCK, arguments)).signed() == INVALID_LINK

        client.link = second
        assert await client.on_link(DESTROY_LINK) == 0
        assert await client.create_link(b"inst1") == 0


def test_link_numbers_are_unique(instrument, monkeypatch):
    numbers = iter([1, 1, 2])
    monkeypatch.setattr("secrets.randbelow", lambda limit: next(numbers))

    async def test():
        async with running(instrument) as server:
            clients = [await Client.connect(server) for _ in range(2)]
            assert [client.link for client in clients] == [1, 2]

    asyncio.run(test())


@run
async def test_read_in_parts(instrument):
    async with running(instrument) as server:
        client = await Client.connect(server)
        await client.write(b"*IDN?")
        assert await client.read(5) == (0, REASON_SIZE, b"Maker")
        assert await client.read(5, TERMCHAR, character=ord(",")) == (0, REASON_CHARACTER, b",")
        assert await client.read(3, TERMCHAR, character=ord(",")) == (0, REASON_SIZE, b"Mod")
        answer = (0, REASON_CHARACTER | REASON_END, b"el 1,42,1.0\n")
        assert await client.read(flags=TERMCHAR, character=ord("\n")) == answer
        await client.write(b"*IDN?")
        assert await client.read(21) == (0, REASON_SIZE | REASON_END, IDENTITY)


@run
async def test_write_in_parts(instrument):
    async with running(instrument) as server:
        client = await Client.connect(server)
        await client.write(b"*ID", flags=0)
        # A trigger does not become a part of the message
        assert await client.simple(TRIGGER) == 0
        assert await client.query(b"N?") == IDENTITY
        assert instrument.voltages == ["trigger"]


@run
async def test_newlines_in_blocks(instrument):
    @instrument.command("DATA?", Block())
    async def data(context, value):
        return value

    async with running(instrument) as server:
        client = await Client.connect(server)
        block = b"#3256" + bytes(range(256))
        assert await client.query(b"DATA? " + block) == block + b"\n"


@run
async def test_message_too_long(instrument):
    async with running(instrument, max_message_length=10) as server:
        client = await Client.connect(server)
        await client.write(b"VOLT 1    ;", flags=0)
        await client.write(b"VOLT 2")
        assert (await client.query(b"SYST:ERR?")).startswith(b"-363,")
        assert instrument.voltages == []


@run
async def test_unread_answers(instrument):
    async with running(instrument) as server:
        client = await Client.connect(server)
        await client.write(b"*IDN?\n\n*IDN?\n")
        # Answers only once the last message has ended
        await client.write(b"VOLT 1")
        assert (await client.query(b"SYST:ERR?")).startswith(b"-410,")
        assert (await client.query(b"SYST:ERR?")).startswith(b"-410,")
        assert (await client.query(b"SYST:ERR?")).startswith(b"0,")
        assert await client.read(io_timeout=1) == (IO_TIMEOUT, 0, b"")
        assert (await client.query(b"SYST:ERR?")).startswith(b"-420,")


@run
async def test_slow_command(instrument):
    async with running(instrument) as server:
        client = await Client.connect(server)
        await client.write(b"SLOW?")
        assert await client.read(io_timeout=1) == (IO_TIMEOUT, 0, b"")
        assert await client.write(b"VOLT 1", io_timeout=1) == IO_TIMEOUT
        assert not await client.read_stb() & 16
        client.send_read()
        instrument.go_on.set()
        assert await client.receive_data() == (0, REASON_END, b"1\n")
        assert (await client.query(b"SYST:ERR?")).startswith(b"0,")


@run
async def test_status_byte(instrument):
    async with running(instrument) as server:
        client = await Client.connect(server)
        await client.write(b"*IDN?")
        while not await client.read_stb() & 16:
            pass
        await client.read()
        assert await client.read_stb() == 0


@run
async def test_clear(instrument):
    async with running(instrument) as server:
        client = await Client.connect(server)
        await client.write(b"SLOW?\nVOLT 1\n")
        await instrument.started.wait()
        assert await client.simple(CLEAR) == 0
        instrument.go_on.set()
        await client.write(b"VOLT", flags=0)
        assert await client.simple(CLEAR) == 0
        assert await client.query(b"*IDN?") == IDENTITY
        assert instrument.voltages == []
        await client.write(b"*IDN?")
        await client.simple(CLEAR)
        assert await client.read(io_timeout=1) == (IO_TIMEOUT, 0, b"")


@run
async def test_abort(instrument):
    async with running(instrument) as server:
        client = await Client.connect(server)
        assert await client.abort() == 0
        await client.write(b"SLOW?")
        client.send_read()
        aborted = asyncio.create_task(client.receive_data())
        while not aborted.done():
            # The read may not have arrived yet
            assert await client.abort() == 0
        assert await aborted == (ABORTED, 0, b"")
        instrument.go_on.set()
        assert await client.read() == (0, REASON_END, b"1\n")


@run
async def test_lock(instrument):
    async with running(instrument) as server:
        first = await Client.connect(server)
        second = await Client.connect(server)
        assert await first.on_link(UNLOCK) == NOT_LOCKED
        assert await first.lock() == 0
        assert await first.lock() == LOCKED
        assert await first.query(b"*IDN?") == IDENTITY
        assert await second.lock() == LOCKED
        assert await second.lock(WAIT_LOCK, 1) == LOCKED
        assert await second.write(b"VOLT 1") == LOCKED
        for procedure in (TRIGGER, CLEAR, REMOTE, LOCAL):
            assert await second.simple(procedure) == LOCKED
        third = await Client.open(server.port)
        assert await third.create_link(lock=True) == LOCKED

        second.send_write(b"VOLT 2", END | WAIT_LOCK, lock_timeout=PATIENT)
        assert await first.query(b"*IDN?") == IDENTITY
        assert instrument.voltages == []
        assert await first.on_link(UNLOCK) == 0
        assert (await second.receive()).signed() == 0
        assert await second.query(b"*IDN?") == IDENTITY
        assert instrument.voltages == [2]
        for procedure in (REMOTE, LOCAL):
            assert await second.simple(procedure) == 0


@run
async def test_lock_ends_with_the_connection(instrument):
    async with running(instrument) as server:
        first = await Client.connect(server, lock=True)
        second = await Client.connect(server)
        await first.write(b"SLOW")
        await instrument.started.wait()
        await first.close()
        assert await second.lock(WAIT_LOCK, 20) == LOCKED
        instrument.go_on.set()
        assert await second.lock(WAIT_LOCK, PATIENT) == 0


@run
async def test_lost_connection(instrument):
    async with running(instrument) as server:
        first = await Client.connect(server, lock=True)
        second = await Client.connect(server)
        third = await Client.connect(server)
        # This one waits for the lock, and must not run when nobody is there any more
        second.send_write(b"VOLT 1", END | WAIT_LOCK, lock_timeout=PATIENT)
        second.send(CREATE_LINK, pack_unsigned(0, 1, PATIENT) + pack_opaque(b"inst0"))
        await second.close()
        # These don't need the client
        first.writer.write(first.write_call(b"SLOW") + first.write_call(b"VOLT 0"))
        await instrument.started.wait()
        first.writer.transport.abort()
        await asyncio.sleep(0.05)
        instrument.go_on.set()
        assert await third.lock(WAIT_LOCK, PATIENT) == 0
        assert instrument.voltages == [0]


@run
async def test_malformed_call(instrument):
    async with running(instrument) as server:
        client = await Client.connect(server)
        client.writer.write(pack_record(b"nonsense"))
        assert await client.reader.read() == b""


@asynccontextmanager
async def interrupt_server(received):
    """The part of a client that gets the service requests."""

    async def serve(reader, writer):
        while (call := await read_record(reader, 1000)) is not None:
            received.put_nowait(call)
        received.put_nowait(None)
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()


def channel_arguments(port, family=0):
    # The address is wrong on purpose
    return pack_unsigned(0x01020304, port, 0x0607B1, 1, family)


def srq_call(number, handle):
    header = pack_unsigned(number, 0, 2, 0x0607B1, 1, 30, 0, 0, 0, 0)
    return header + pack_opaque(handle)


@run
async def test_service_requests(instrument):
    received = asyncio.Queue()

    async def enable(client, active, handle=b"abc"):
        arguments = pack_unsigned(client.link, active) + pack_opaque(handle)
        return (await client.call(ENABLE_SRQ, arguments)).signed()

    async with running(instrument) as server, interrupt_server(received) as port:
        client = await Client.connect(server)
        assert await enable(client, True, bytes(41)) == INVALID_PARAMETER
        assert await enable(client, True) == 0
        # There is no channel yet
        assert await client.query(b"*SRE 16;*IDN?") == IDENTITY

        arguments = channel_arguments(port)
        assert (await client.call(CREATE_INTR, arguments)).signed() == 0
        assert (await client.call(CREATE_INTR, arguments)).signed() == CHANNEL_EXISTS
        await client.write(b"*IDN?")
        assert await received.get() == srq_call(1, b"abc")
        assert await client.read_stb() == 64 + 16
        await client.read()
        await client.query(b"*IDN?")
        assert await received.get() == srq_call(2, b"abc")

        assert await enable(client, False) == 0
        await client.query(b"*IDN?")
        assert (await client.call(DESTROY_INTR)).signed() == 0
        assert await received.get() is None
        assert (await client.call(DESTROY_INTR)).signed() == NO_CHANNEL


@run
async def test_service_request_channel_ends_with_the_connection(instrument):
    received = asyncio.Queue()
    async with running(instrument) as server, interrupt_server(received) as port:
        client = await Client.connect(server)
        assert (await client.call(CREATE_INTR, channel_arguments(port))).signed() == 0
        await client.close()
        assert await received.get() is None


@run
async def test_service_request_channel_fails(instrument):
    async with running(instrument) as server:
        client = await Client.connect(server)
        with socket.socket() as sock:
            # Nobody listens here
            sock.bind(("127.0.0.1", 0))
            arguments = channel_arguments(sock.getsockname()[1])
            assert (await client.call(CREATE_INTR, arguments)).signed() == NO_CHANNEL
        with socket.create_server(("127.0.0.1", 0)) as sock:
            # Without the upper bits, it is the port of this server
            arguments = channel_arguments(0x10000 + sock.getsockname()[1])
            assert (await client.call(CREATE_INTR, arguments)).signed() == NO_CHANNEL
        udp = channel_arguments(1234, family=1)
        assert (await client.call(CREATE_INTR, udp)).signed() == NOT_SUPPORTED


@run
async def test_service_request_channel_closed_by_the_client(instrument):
    writers = asyncio.Queue()
    listener = await asyncio.start_server(lambda _, writer: writers.put_nowait(writer), "127.0.0.1")
    async with listener, running(instrument) as server:
        client = await Client.connect(server)
        arguments = channel_arguments(listener.sockets[0].getsockname()[1])
        assert (await client.call(CREATE_INTR, arguments)).signed() == 0
        (await writers.get()).transport.abort()
        enable = pack_unsigned(client.link, 1) + pack_opaque(b"")
        assert (await client.call(ENABLE_SRQ, enable)).signed() == 0
        await client.write(b"*SRE 16")
        # At the latest the second request notices that the client does not listen any more
        for _ in range(5):
            assert await client.query(b"*IDN?") == IDENTITY
            await asyncio.sleep(0.02)


def test_close_while_a_command_runs(instrument):
    async def test():
        async with running(instrument) as server:
            client = await Client.connect(server, lock=True)
            await client.write(b"SLOW")
            await instrument.started.wait()
            await server.close()
            # Nothing is left of the client
            await server.start()
            assert await (await Client.connect(server)).lock() == 0

    asyncio.run(test())


@run
async def test_scpi_lock_ends_with_the_connection(instrument):
    instrument.add_lock_commands()
    async with running(instrument) as server:
        first = await Client.connect(server)
        second = await Client.connect(server)
        assert await first.query(b"SYST:LOCK:REQ?") == b"1\n"
        assert await second.query(b"SYST:LOCK:REQ?") == b"0\n"
        await first.close()
        while await second.query(b"SYST:LOCK:REQ?") == b"0\n":
            pass
