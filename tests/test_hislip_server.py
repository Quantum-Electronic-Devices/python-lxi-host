import asyncio
from contextlib import asynccontextmanager

import pytest

from lxi_host.hislip import (
    ErrorCode,
    FatalErrorCode,
    HislipServer,
    Message,
    MessageType,
    read_message,
)
from lxi_host.scpi import Block, Identity, Instrument, Questionable

TIMEOUT = 10
FIRST_ID = 0xFFFFFF00
IDENTITY = b"Maker,Model 1,42,1.0\n"


@pytest.fixture
def instrument():
    return Instrument(Identity("Maker", "Model 1", "42", "1.0"))


@asynccontextmanager
async def running(instrument, **options):
    instruments = instrument if isinstance(instrument, dict) else {"hislip0": instrument}
    server = HislipServer(instruments, "127.0.0.1", 0, **options)
    await server.start()
    try:
        async with asyncio.timeout(TIMEOUT):
            yield server
    finally:
        await server.close()


class Channel:
    @classmethod
    async def open(cls, server):
        self = cls()
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", server.port)
        return self

    def send(self, *args, **options):
        self.writer.write(bytes(Message(*args, **options)))

    async def receive(self):
        return await read_message(self.reader, 1 << 30)

    async def ask(self, *args, **options):
        self.send(*args, **options)
        return await self.receive()


class Client:
    """A client that sends exactly what a test wants, right or wrong."""

    @classmethod
    async def open(cls, server, name=b"hislip0", version=0x0101):
        self = cls()
        self.sync = await Channel.open(server)
        self.response = await self.sync.ask(MessageType.INITIALIZE, 0, version << 16, name)
        assert self.response.type is MessageType.INITIALIZE_RESPONSE
        self.asynchronous = await Channel.open(server)
        response = await self.asynchronous.ask(
            MessageType.ASYNC_INITIALIZE, 0, self.response.parameter & 0xFFFF
        )
        assert response == Message(MessageType.ASYNC_INITIALIZE_RESPONSE)
        self.next_id = FIRST_ID
        return self

    def write(self, text, delivered=False, message_type=MessageType.DATA_END):
        message_id = self.next_id
        self.next_id = (self.next_id + 2) & 0xFFFFFFFF
        self.sync.send(message_type, int(delivered), message_id, text)
        return message_id

    async def query(self, text, delivered=False):
        message_id = self.write(text, delivered)
        answer = await self.sync.receive()
        assert (answer.type, answer.parameter) == (MessageType.DATA_END, message_id)
        return answer.payload

    async def status(self, message_id, delivered=False):
        response = await self.asynchronous.ask(
            MessageType.ASYNC_STATUS_QUERY, int(delivered), message_id
        )
        assert response.type is MessageType.ASYNC_STATUS_RESPONSE
        return response.control_code


def slow_command(instrument):
    """Add a query that waits for release after it has set started."""
    started, release = asyncio.Event(), asyncio.Event()

    @instrument.command("SLOW?")
    async def slow(context):
        started.set()
        await release.wait()
        return 1

    return started, release


def record(instrument, pattern):
    calls = []

    @instrument.command(pattern)
    async def handler(context):
        calls.append(pattern)

    return calls


def test_queries(instrument):
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            assert client.response.control_code == 0
            assert client.response.parameter >> 16 == 0x0101
            assert await client.query(b"*IDN?\n") == IDENTITY
            # In two parts, and without a newline
            client.write(b"SYST:", True, MessageType.DATA)
            assert await client.query(b"VERS?") == b"1999.0\n"
            assert await client.query(b"SYST:ERR?", True) == b'0,"No error"\n'

    asyncio.run(main())


@pytest.mark.parametrize(("offered", "agreed"), [(0x0100, 0x0100), (0x0300, 0x0200)])
def test_lower_version_is_used(instrument, offered, agreed):
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server, version=offered)
            assert client.response.parameter >> 16 == agreed

    asyncio.run(main())


def test_instruments_can_change_while_the_server_runs(instrument):
    async def main():
        instruments = {"hislip0": instrument}
        async with running(instruments) as server:
            instruments["second"] = Instrument(Identity("Maker", "Model 2", "43", "1.0"))
            for name, answer in (
                (b"Second", b"Maker,Model 2,43,1.0\n"),
                (b"hislip0", IDENTITY),
                (b"", IDENTITY),
            ):
                client = await Client.open(server, name)
                assert await client.query(b"*IDN?") == answer
            instruments.clear()
            for name in b"", b"hislip0", b"\xff":
                channel = await Channel.open(server)
                error = await channel.ask(MessageType.INITIALIZE, 0, 0x01010000, name)
                assert error.type is MessageType.FATAL_ERROR
                assert error.control_code == FatalErrorCode.INVALID_INITIALIZATION
                assert await channel.receive() is None

    asyncio.run(main())


def test_wrong_ways_to_connect(instrument):
    async def fails(channel, code, *message):
        error = await channel.ask(*message)
        assert (error.type, error.control_code) == (MessageType.FATAL_ERROR, code)
        assert await channel.receive() is None

    async def main():
        async with running(instrument, max_clients=1) as server:
            channel = await Channel.open(server)
            await fails(channel, FatalErrorCode.INVALID_INITIALIZATION, MessageType.DATA_END)
            channel = await Channel.open(server)
            channel.writer.write(b"GET / HTTP/1.1\r\n\r\n")
            assert (await channel.receive()).control_code == FatalErrorCode.POORLY_FORMED_HEADER

            client = await Client.open(server)
            session_id = client.response.parameter & 0xFFFF
            for wrong_id in session_id, session_id ^ 1:
                await fails(
                    await Channel.open(server),
                    FatalErrorCode.INVALID_INITIALIZATION,
                    *(MessageType.ASYNC_INITIALIZE, 0, wrong_id),
                )
            await fails(
                await Channel.open(server), FatalErrorCode.TOO_MANY_CLIENTS, MessageType.INITIALIZE
            )
            # None of this disturbs the client
            assert await client.query(b"*IDN?") == IDENTITY

    asyncio.run(main())


def test_command_before_the_asynchronous_channel_is_not_run(instrument):
    calls = record(instrument, "ON")

    async def main():
        async with running(instrument) as server:
            channel = await Channel.open(server)
            await channel.ask(MessageType.INITIALIZE, 0, 0x01010000)
            error = await channel.ask(MessageType.DATA_END, 0, FIRST_ID, b"ON")
            assert error.control_code == FatalErrorCode.CHANNELS_NOT_ESTABLISHED

    asyncio.run(main())
    assert calls == []


def test_unknown_messages_do_not_end_the_connection(instrument):
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            for channel in client.sync, client.asynchronous:
                error = await channel.ask(MessageType.ASYNC_LOCK_RESPONSE)
                assert (error.type, error.control_code) == (
                    MessageType.ERROR,
                    ErrorCode.UNKNOWN_MESSAGE_TYPE,
                )
            error = await client.asynchronous.ask(MessageType.ASYNC_REMOTE_LOCAL_CONTROL, 7)
            assert error.control_code == ErrorCode.UNKNOWN_CONTROL_CODE
            response = await client.asynchronous.ask(MessageType.ASYNC_REMOTE_LOCAL_CONTROL, 6)
            assert response == Message(MessageType.ASYNC_REMOTE_LOCAL_RESPONSE)
            assert await client.query(b"*IDN?") == IDENTITY

    asyncio.run(main())


def test_newlines_in_blocks(instrument):
    @instrument.command("DATA?", Block())
    async def data(context, value):
        return value

    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            block = b"#3256" + bytes(range(256))
            assert await client.query(b"\nDATA? " + block) == block + b"\n"
            assert await client.query(b"DATA? #0\n\n\n") == b"#12\n\n\n"

    asyncio.run(main())


def test_long_answer_is_split(instrument):
    @instrument.command("LONG?")
    async def long(context):
        return "1" * 250

    async def main():
        async with running(instrument, max_message_length=1000) as server:
            client = await Client.open(server)
            response = await client.asynchronous.ask(
                MessageType.ASYNC_MAXIMUM_MESSAGE_SIZE, payload=(116).to_bytes(8, "big")
            )
            assert response.type is MessageType.ASYNC_MAXIMUM_MESSAGE_SIZE_RESPONSE
            assert int.from_bytes(response.payload, "big") == 1000
            message_id = client.write(b"LONG?")
            parts = [await client.sync.receive() for _ in range(3)]
            assert [part.type for part in parts] == [MessageType.DATA] * 2 + [MessageType.DATA_END]
            assert {part.parameter for part in parts} == {message_id}
            assert [len(part.payload) for part in parts] == [100, 100, 51]

    asyncio.run(main())


@pytest.mark.parametrize("lengths", [[1001], [600, 600], [1001, 3], [3, 1001], [3, 1001, 3]])
def test_no_part_of_a_message_that_is_too_long_is_run(instrument, lengths):
    calls = record(instrument, "ON")

    async def main():
        async with running(instrument, max_message_length=1000) as server:
            client = await Client.open(server)
            for number, length in enumerate(lengths, start=1):
                last = number == len(lengths)
                message_type = MessageType.DATA_END if last else MessageType.DATA
                client.write((b"ON;" * length)[:length], message_type=message_type)
                if length > 1000:
                    error = await client.sync.receive()
                    assert error.control_code == ErrorCode.MESSAGE_TOO_LARGE
            assert await client.query(b"SYST:ERR?;ERR?") == (
                b'-363,"Input buffer overrun";0,"No error"\n'
            )

    asyncio.run(main())
    assert calls == []


def test_status_query_shows_an_unread_answer(instrument):
    async def main():
        started, release = slow_command(instrument)
        async with running(instrument) as server:
            client = await Client.open(server)
            assert await client.status(0xFFFFFEFE) == 0
            client.write(b"WRONG;*ESE 32")
            message_id = client.write(b"*ESE 32;*SRE 16;SLOW?")
            await started.wait()
            # The command still runs, and an error is waiting
            assert await client.status(message_id) == 4 + 32
            release.set()
            assert (await client.sync.receive()).payload == b"1\n"
            request = await client.asynchronous.receive()
            assert request == Message(MessageType.ASYNC_SERVICE_REQUEST, 4 + 16 + 32 + 64)
            assert await client.status(message_id) == 4 + 16 + 32 + 64
            # A status query from before the last command does not mean its answer
            assert await client.status(message_id - 2) == 4 + 32
            assert await client.status(message_id, delivered=True) == 4 + 32
            assert await client.status(message_id) == 4 + 32
            assert await client.query(b"SYST:ERR?;ERR?") == (
                b'-113,"Undefined header;:WRONG";0,"No error"\n'
            )

    asyncio.run(main())


def test_answer_that_the_client_did_not_wait_for_is_dropped(instrument):
    async def main():
        started, release = slow_command(instrument)
        async with running(instrument) as server:
            client = await Client.open(server)
            client.write(b"SLOW?")
            await started.wait()
            next_id = client.write(b"*OPC?")
            # The error shows that the server has read everything before it
            error = await client.sync.ask(MessageType.ASYNC_LOCK_RESPONSE)
            assert error.type is MessageType.ERROR
            release.set()
            assert await client.sync.receive() == Message(MessageType.INTERRUPTED, 0, next_id)
            assert await client.asynchronous.receive() == Message(
                MessageType.ASYNC_INTERRUPTED, 0, next_id
            )
            answer = await client.sync.receive()
            assert (answer.payload, answer.parameter) == (b"1\n", next_id)
            assert await client.query(b"SYST:ERR?;ERR?", True) == (
                b'-410,"Query INTERRUPTED";0,"No error"\n'
            )

    asyncio.run(main())


def test_answer_that_the_client_did_not_read_is_an_error(instrument):
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            await client.query(b"*IDN?")
            assert await client.query(b"SYST:ERR?", delivered=False) == (
                b'-410,"Query INTERRUPTED"\n'
            )

    asyncio.run(main())


def test_two_messages_in_one(instrument):
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            assert await client.query(b"*CLS\n*OPC?\n") == b"1\n"
            assert await client.query(b"*IDN?\nSYST:ERR?\n", True) == b'-410,"Query INTERRUPTED"\n'

    asyncio.run(main())


@pytest.mark.parametrize("mode", [0, 1])
def test_device_clear(instrument, mode):
    calls = record(instrument, "ON")

    async def main():
        started, release = slow_command(instrument)
        async with running(instrument) as server:
            client = await Client.open(server)
            client.write(b"*ESE 5;SLOW?;:ON")
            client.write(b"ON")
            client.write(b"ON;", message_type=MessageType.DATA)
            await started.wait()
            response = await client.asynchronous.ask(MessageType.ASYNC_DEVICE_CLEAR)
            assert response == Message(MessageType.ASYNC_DEVICE_CLEAR_ACKNOWLEDGE)
            client.write(b"ON")
            client.sync.send(MessageType.DEVICE_CLEAR_COMPLETE, mode)
            release.set()
            response = await client.sync.receive()
            assert response == Message(MessageType.DEVICE_CLEAR_ACKNOWLEDGE, mode)
            client.next_id = FIRST_ID
            assert await client.query(b"*ESE?;:SYST:ERR?") == b'5;0,"No error"\n'

    asyncio.run(main())
    assert calls == []


async def clear(client, mode, previous_mode):
    """Clear the device and choose the mode, 1 for overlapped and 0 for synchronized."""
    response = await client.asynchronous.ask(MessageType.ASYNC_DEVICE_CLEAR)
    assert response == Message(MessageType.ASYNC_DEVICE_CLEAR_ACKNOWLEDGE, previous_mode)
    response = await client.sync.ask(MessageType.DEVICE_CLEAR_COMPLETE, mode)
    assert response == Message(MessageType.DEVICE_CLEAR_ACKNOWLEDGE, mode)
    client.next_id = FIRST_ID


def test_overlapped_mode_keeps_all_answers(instrument):
    # As in the LXI Test Procedures
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            await clear(client, 1, 0)
            client.write(b"*CLS")
            client.write(b"*IDN?")
            client.write(b"*OPC?\n*ESE?\n")
            client.write(b"SYST:ERR?")
            answers = [await client.sync.receive() for _ in range(4)]
            assert [answer.payload for answer in answers] == [
                IDENTITY,
                b"1\n",
                b"0\n",
                b'0,"No error"\n',
            ]
            # The numbers count the answers, not the messages of the client
            assert [answer.parameter for answer in answers] == [FIRST_ID + 2 * i for i in range(4)]
            # Back in the synchronized mode, only the last answer counts
            await clear(client, 0, 1)
            client.write(b"*IDN?\n*OPC?\n")
            assert (await client.sync.receive()).payload == b"1\n"

    asyncio.run(main())


def test_status_in_overlapped_mode(instrument):
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            await clear(client, 1, 0)
            assert await client.status(FIRST_ID - 2) == 0
            client.write(b"*CLS;*SRE 16")
            client.write(b"*IDN?")
            request = Message(MessageType.ASYNC_SERVICE_REQUEST, 16 + 64)
            assert await client.asynchronous.receive() == request
            assert await client.status(FIRST_ID - 2) == 16 + 64
            # The client has not told that it has read the first answer, but the second one is new
            client.write(b"*OPC?")
            assert await client.asynchronous.receive() == request
            assert await client.status(FIRST_ID) == 16 + 64
            assert await client.status(FIRST_ID + 2) == 0
            assert (await client.sync.receive()).payload == IDENTITY
            assert (await client.sync.receive()).payload == b"1\n"
            client.write(b"*STB?")
            assert (await client.sync.receive()).payload == b"0\n"

    asyncio.run(main())


def test_long_answer_in_overlapped_mode(instrument):
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            await client.asynchronous.ask(
                MessageType.ASYNC_MAXIMUM_MESSAGE_SIZE, payload=(16 + 10).to_bytes(8, "big")
            )
            await clear(client, 1, 0)
            client.write(b"*IDN?")
            client.write(b"*OPC?")
            answers = [await client.sync.receive() for _ in range(4)]
            assert b"".join(answer.payload for answer in answers) == IDENTITY + b"1\n"
            assert [answer.parameter for answer in answers] == [FIRST_ID + 2 * i for i in range(4)]

    asyncio.run(main())


def test_trigger(instrument):
    calls = record(instrument, "*TRG")

    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            client.write(b"", message_type=MessageType.TRIGGER)
            assert await client.query(b"SYST:ERR?") == b'0,"No error"\n'

    asyncio.run(main())
    assert calls == ["*TRG"]


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_last_commands_are_run_after_the_client_has_closed(instrument, order):
    async def main():
        started, release = slow_command(instrument)
        done = asyncio.Event()

        @instrument.command("OFF")
        async def off(context):
            done.set()

        async with running(instrument) as server:
            client = await Client.open(server)
            client.write(b"SLOW?")
            client.write(b"OFF")
            channels = client.sync, client.asynchronous
            for index in order:
                channels[index].writer.close()
            await started.wait()
            release.set()
            await done.wait()

    asyncio.run(main())


def test_close_ends_connections_and_running_commands(instrument):
    async def main():
        started, _ = slow_command(instrument)
        async with running(instrument) as server:
            idle, busy = await Client.open(server), await Client.open(server)
            half = await Channel.open(server)
            await half.ask(MessageType.INITIALIZE, 0, 0x01010000)
            busy.write(b"SLOW?")
            await started.wait()
            await server.close()
            for channel in idle.sync, idle.asynchronous, busy.sync, busy.asynchronous, half:
                try:
                    assert await channel.receive() is None
                except ConnectionError:
                    pass

    asyncio.run(main())


def test_service_request_for_an_answer(instrument):
    # As in the LXI Test Procedures
    async def main():
        async with running(instrument) as server:
            client, other = await Client.open(server), await Client.open(server)
            client.write(b"*CLS;*ESE 32;*SRE 48\n")
            message_id = client.write(b"*IDN?\n")
            request = await client.asynchronous.receive()
            assert request == Message(MessageType.ASYNC_SERVICE_REQUEST, 16 + 64)
            assert await client.status(message_id) == 16 + 64
            # The client was told, so there is no request any more, but still an answer
            assert await client.status(message_id) == 16
            assert (await client.sync.receive()).payload == IDENTITY
            assert await client.status(message_id, delivered=True) == 0
            # The other client has not asked for it
            await other.query(b"*IDN?\n")
            assert await other.status(other.next_id) == 0

    asyncio.run(main())


def test_service_request_for_a_condition(instrument):
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            message = b"*CLS;*SRE 8;STAT:QUES:ENAB 1;*OPC?\n"
            assert await client.query(message) == b"1\n"
            instrument.questionable.set(Questionable.VOLTAGE)
            request = await client.asynchronous.receive()
            assert request == Message(MessageType.ASYNC_SERVICE_REQUEST, 8 + 16 + 64)
            # Reading the event ends the request, so the next one is new
            assert await client.query(b"STAT:QUES?\n", delivered=True) == b"1\n"
            instrument.questionable.set(Questionable.VOLTAGE, False)
            instrument.questionable.set(Questionable.VOLTAGE)
            assert (await client.asynchronous.receive()).type is MessageType.ASYNC_SERVICE_REQUEST
            assert await client.status(0, delivered=True) == 8 + 64
            client.sync.writer.close()
            client.asynchronous.writer.close()
            # Nobody is left to be told
            await asyncio.sleep(0.05)
            instrument.questionable.set(Questionable.VOLTAGE, False)
            instrument.questionable.set(Questionable.VOLTAGE)

    asyncio.run(main())


@pytest.mark.parametrize("start", [b"", b"HS"])
def test_client_leaves_before_its_first_message(instrument, start):
    async def main():
        async with running(instrument) as server:
            channel = await Channel.open(server)
            channel.writer.write(start)
            channel.writer.write_eof()
            assert await channel.reader.read() == b""
            await Client.open(server)

    asyncio.run(main())


def test_client_without_a_second_channel_is_disconnected(instrument, monkeypatch):
    monkeypatch.setattr("lxi_host.hislip.server._SETUP_TIMEOUT", 0.1)

    async def main():
        async with running(instrument) as server:
            channel = await Channel.open(server)
            await channel.ask(MessageType.INITIALIZE, 0, 0x0101 << 16, b"hislip0")
            assert await channel.reader.read() == b""
            # The others can take their time after the setup
            client = await Client.open(server)
            await asyncio.sleep(0.2)
            assert await client.query(b"*IDN?") == IDENTITY

    asyncio.run(main())


def test_each_session_has_its_own_id(instrument, monkeypatch):
    ids = iter([7, 7, 7, 8])
    monkeypatch.setattr("lxi_host.hislip.server.secrets.randbelow", lambda limit: next(ids))

    async def main():
        async with running(instrument) as server:
            clients = [await Client.open(server) for _ in range(2)]
            assert [client.response.parameter & 0xFFFF for client in clients] == [7, 8]

    asyncio.run(main())


@pytest.mark.parametrize("name", ["sync", "asynchronous"])
def test_connection_breaks_inside_a_message(instrument, name):
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            assert await client.query(b"*OPC?") == b"1\n"
            channel = getattr(client, name)
            channel.writer.write(b"HS")
            channel.writer.write_eof()
            assert await channel.reader.read() == b""

    asyncio.run(main())


@pytest.mark.parametrize("name", ["sync", "asynchronous"])
def test_error_messages_of_a_client(instrument, name):
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            channel = getattr(client, name)
            channel.send(MessageType.ERROR, ErrorCode.UNIDENTIFIED, 0, b"Something is wrong")
            # The session goes on
            assert await client.query(b"*OPC?") == b"1\n"
            assert await client.status(client.next_id) == 0
            channel.send(MessageType.FATAL_ERROR, FatalErrorCode.UNIDENTIFIED, 0, b"I give up")
            assert await channel.reader.read() == b""

    asyncio.run(main())


@pytest.mark.parametrize("name", ["sync", "asynchronous"])
def test_fatal_errors_end_both_channels(instrument, name):
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            getattr(client, name).send(MessageType.INITIALIZE)
            for channel in client.sync, client.asynchronous:
                error = await channel.receive()
                assert error.type is MessageType.FATAL_ERROR
                assert error.control_code == FatalErrorCode.INVALID_INITIALIZATION

    asyncio.run(main())


@pytest.mark.parametrize(
    ("message", "code"),
    [
        (Message(MessageType.ASYNC_MAXIMUM_MESSAGE_SIZE, payload=b"1"), ErrorCode.UNIDENTIFIED),
        (Message(MessageType.ASYNC_LOCK, 5), ErrorCode.UNKNOWN_CONTROL_CODE),
    ],
)
def test_wrong_values_on_the_asynchronous_channel(instrument, message, code):
    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            client.asynchronous.writer.write(bytes(message))
            error = await client.asynchronous.receive()
            assert (error.type, error.control_code) == (MessageType.ERROR, code)
            assert await client.status(client.next_id) == 0

    asyncio.run(main())


def test_client_leaves_while_its_query_runs(instrument):
    async def main():
        started, release = slow_command(instrument)
        async with running(instrument) as server:
            client = await Client.open(server)
            client.write(b"SLOW?")
            await started.wait()
            client.sync.writer.write_eof()
            await asyncio.sleep(0.05)
            release.set()
            # The client has only finished sending, so it still gets the answer
            assert (await client.sync.receive()).payload == b"1\n"
            assert await client.sync.receive() is None

    asyncio.run(main())


def test_condition_changes_while_a_client_leaves(instrument):
    async def main():
        started, release = slow_command(instrument)
        async with running(instrument) as server:
            client = await Client.open(server)
            await client.query(b"*CLS;*SRE 8;STAT:QUES:ENAB 1;*OPC?")
            client.write(b"SLOW?", delivered=True)
            await started.wait()
            client.asynchronous.writer.close()
            await asyncio.sleep(0.05)
            # The command still runs, but there is no channel for the service request any more
            instrument.questionable.set(Questionable.VOLTAGE)
            release.set()
            assert (await client.sync.receive()).payload == b"1\n"

    asyncio.run(main())


def test_device_clear_stops_a_long_answer(instrument):
    size = 50_000_000

    @instrument.command("LONG?")
    async def long(context):
        return "x" * size

    async def main():
        async with running(instrument) as server:
            client = await Client.open(server)
            client.write(b"LONG?")
            first = await client.sync.receive()
            assert first.type is MessageType.DATA
            # The client does not read the rest, so the server has to wait in the middle of it
            await asyncio.sleep(0.1)
            await client.asynchronous.ask(MessageType.ASYNC_DEVICE_CLEAR)
            client.sync.send(MessageType.DEVICE_CLEAR_COMPLETE)
            received = len(first.payload)
            while (message := await client.sync.receive()).type is MessageType.DATA:
                received += len(message.payload)
            assert message == Message(MessageType.DEVICE_CLEAR_ACKNOWLEDGE)
            assert received < size
            client.next_id = FIRST_ID
            assert await client.query(b"*IDN?") == IDENTITY

    asyncio.run(main())
