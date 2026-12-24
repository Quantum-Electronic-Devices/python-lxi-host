import asyncio
from contextlib import asynccontextmanager

import pytest

from lxi_host.scpi import Block, Identity, Instrument, Number, TcpServer

TIMEOUT = 10


@pytest.fixture
def instrument():
    return Instrument(Identity("Maker", "Model 1", "42", "1.0"))


@asynccontextmanager
async def running(instrument, **options):
    server = TcpServer(instrument, "127.0.0.1", 0, **options)
    await server.start()
    try:
        async with asyncio.timeout(TIMEOUT):
            yield server
    finally:
        await server.close()


async def connect(server):
    return await asyncio.open_connection("127.0.0.1", server.port)


async def ask(client, message):
    reader, writer = client
    writer.write(message)
    return await reader.readline()


def test_answers_end_with_a_newline(instrument):
    async def main():
        async with running(instrument) as server:
            client = await connect(server)
            assert await ask(client, b"*IDN?\r\n") == b"Maker,Model 1,42,1.0\n"
            # Several messages in one packet, and one message in two packets
            assert await ask(client, b"SYST:VERS?\n*CLS\nSYST:ERR?\nSYST:") == b"1999.0\n"
            assert await client[0].readline() == b'0,"No error"\n'
            assert await ask(client, b"VERS?\n") == b"1999.0\n"

    asyncio.run(main())


def test_each_client_has_its_own_errors_and_no_user(instrument):
    users = []

    @instrument.command("USER")
    async def user(context):
        users.append(context.user)

    async def main():
        async with running(instrument) as server:
            first, second = await connect(server), await connect(server)
            assert await ask(first, b"USER;WRONG\n*IDN?\n") == b"Maker,Model 1,42,1.0\n"
            assert await ask(second, b"SYST:ERR?\n") == b'0,"No error"\n'
            assert await ask(first, b"SYST:ERR?\n") == b'-113,"Undefined header;:WRONG"\n'

    asyncio.run(main())
    assert users == [None]


def test_slow_command_does_not_block_other_clients(instrument):
    async def main():
        started, release = asyncio.Event(), asyncio.Event()

        @instrument.command("SLOW?")
        async def slow(context):
            started.set()
            await release.wait()
            return 1

        async with running(instrument) as server:
            first, second = await connect(server), await connect(server)
            answer = asyncio.create_task(ask(first, b"SLOW?\n"))
            await started.wait()
            assert await ask(second, b"SYST:VERS?\n") == b"1999.0\n"
            assert not answer.done()
            release.set()
            assert await answer == b"1\n"

    asyncio.run(main())


@pytest.mark.parametrize("length", [101, 150, 1000, 100_000])
def test_no_part_of_a_message_that_is_too_long_is_run(instrument, length):
    calls = []

    @instrument.command("ON")
    async def on(context):
        calls.append(1)

    async def main():
        async with running(instrument, max_message_length=100) as server:
            client = await connect(server)
            message = b"ON;" * (length // 3 + 1) + b"\n"
            answer = await ask(client, message + b"SYST:ERR?;ERR?\n")
            assert answer == b'-363,"Input buffer overrun";0,"No error"\n'

    asyncio.run(main())
    assert calls == []


def test_newlines_in_blocks(instrument):
    @instrument.command("DATA?", Block(), Block(optional=True))
    async def data(context, *values):
        return values

    async def main():
        async with running(instrument, max_message_length=100) as server:
            reader, writer = await connect(server)
            block = b"#260" + bytes(range(60))
            # The first message arrives in two packets
            writer.write(b"DATA? " + block[:20])
            await asyncio.sleep(0.01)
            writer.write(block[20:] + b" , #12\n\n\nDATA? #0a\nDATA?\n")
            answers = block + b",#12\n\n\n#11a\n"
            assert await reader.readexactly(len(answers)) == answers
            # One is too long, and so are two together
            writer.write(b"DATA? #291" + b"N" + b"ON\n" * 30 + b"\n")
            writer.write(b"DATA? " + block + b"," + block + b"\nSYST:ERR:NEXT?;NEXT?;NEXT?;NEXT?\n")
            overrun = b'-363,"Input buffer overrun"'
            assert await reader.readline() == b";".join(
                [b'-109,"Missing parameter"', overrun, overrun, b'0,"No error"\n']
            )

    asyncio.run(main())


def test_message_that_was_cut_off_is_not_run(instrument):
    values = []

    @instrument.command("POWer", Number())
    async def power(context, value):
        values.append(value)

    async def main():
        async with running(instrument) as server:
            reader, writer = await connect(server)
            writer.write(b"POW 1\nSYST:VERS?\nPOW 10")
            writer.write_eof()
            # What was asked before is still answered
            assert await reader.read() == b"1999.0\n"

    asyncio.run(main())
    assert values == [1]


def test_characters_outside_ascii(instrument):
    @instrument.command("UNIT?")
    async def unit(context):
        return '"µW"'

    async def main():
        async with running(instrument) as server:
            client = await connect(server)
            assert await ask(client, b"UNIT?\n") == b'"?W"\n'
            assert (
                await ask(client, b"\xff\xfe\nSYST:ERR?\n") == b'-110,"Command header error;??"\n'
            )

    asyncio.run(main())


def test_close_ends_connections_and_running_commands(instrument):
    cancelled = []

    async def main():
        started = asyncio.Event()

        @instrument.command("WAIT")
        async def wait(context):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.append(1)
                raise

        async with running(instrument) as server:
            idle, busy = await connect(server), await connect(server)
            busy[1].write(b"WAIT\n")
            await started.wait()
            port = server.port
            await server.close()
            for reader, _ in idle, busy:
                try:
                    assert await reader.read() == b""
                except ConnectionError:
                    pass
            # The port is free again
            again = TcpServer(instrument, "127.0.0.1", port)
            await again.start()
            await again.close()

    asyncio.run(main())
    assert cancelled == [1]


def test_close_does_not_wait_for_a_client_that_reads_nothing(instrument):
    async def main():
        asked = asyncio.Event()

        @instrument.command("LONG?")
        async def long(context):
            asked.set()
            return "1" * 50_000_000

        async with running(instrument) as server:
            _, writer = await connect(server)
            writer.write(b"LONG?\n")
            writer.write_eof()
            await asked.wait()
            # And one that was only just accepted
            await connect(server)
            await server.close()

    asyncio.run(main())


def test_client_that_resets_the_connection_does_not_disturb_others(instrument, caplog):
    async def main():
        async with running(instrument) as server:
            rude, other = await connect(server), await connect(server)
            await ask(rude, b"*IDN?\n")
            rude[1].write(b"*IDN?\n" * 1000)
            rude[1].transport.abort()
            assert await ask(other, b"SYST:VERS?\n") == b"1999.0\n"

    asyncio.run(main())
    assert not [record for record in caplog.records if record.levelname == "ERROR"]


def test_port_is_known_before_the_start(instrument):
    assert TcpServer(instrument).port == 5025


def test_start_errors(instrument):
    async def main():
        async with running(instrument) as server:
            with pytest.raises(RuntimeError):
                await server.start()
            with pytest.raises(OSError):
                await TcpServer(instrument, "127.0.0.1", server.port).start()

    asyncio.run(main())


def test_too_many_clients(instrument):
    async def main():
        async with running(instrument, max_clients=2) as server:
            first, second = await connect(server), await connect(server)
            assert await ask(first, b"SYST:VERS?\n") == b"1999.0\n"
            assert await ask(second, b"SYST:VERS?\n") == b"1999.0\n"
            refused, _ = await connect(server)
            assert await refused.read() == b""
            # The others stay, and there is room again when one of them leaves
            assert await ask(second, b"SYST:VERS?\n") == b"1999.0\n"
            first[1].close()
            while True:
                third = await connect(server)
                try:
                    if answer := await ask(third, b"SYST:VERS?\n"):
                        break
                except ConnectionError:
                    await asyncio.sleep(0.01)
            assert answer == b"1999.0\n"

    asyncio.run(main())


def test_several_addresses(instrument, addresses):
    async def main():
        server = TcpServer(instrument, addresses, 0)
        await server.start()
        try:
            for host in addresses:
                client = await asyncio.open_connection(host, server.port)
                assert await ask(client, b"SYST:VERS?\n") == b"1999.0\n"
                client[1].close()
        finally:
            await server.close()

    asyncio.run(main())
