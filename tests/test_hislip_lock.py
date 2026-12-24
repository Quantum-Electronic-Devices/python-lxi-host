import asyncio
from collections.abc import Awaitable, Callable

import pytest
from test_hislip_server import Client, record, running, slow_command

from lxi_host.hislip import ErrorCode, Message, MessageType
from lxi_host.hislip.lock import InstrumentLock
from lxi_host.scpi import Identity, Instrument

FAILED, SUCCESS, SHARED_RELEASED, ERROR = range(4)
RELEASE, REQUEST = 0, 1
BEFORE_FIRST_ID = 0xFFFFFEFE


@pytest.fixture
def instrument() -> Instrument:
    return Instrument(Identity("Maker", "Model 1", "42", "1.0"))


async def request(client: Client, key: bytes = b"", milliseconds: int = 0) -> int:
    response = await client.asynchronous.ask(MessageType.ASYNC_LOCK, REQUEST, milliseconds, key)
    assert response.type is MessageType.ASYNC_LOCK_RESPONSE
    return response.control_code


async def release(client: Client, message_id: int = BEFORE_FIRST_ID) -> int:
    response = await client.asynchronous.ask(MessageType.ASYNC_LOCK, RELEASE, message_id)
    assert response.type is MessageType.ASYNC_LOCK_RESPONSE
    return response.control_code


async def info(client: Client) -> tuple[int, int]:
    response = await client.asynchronous.ask(MessageType.ASYNC_LOCK_INFO)
    assert response.type is MessageType.ASYNC_LOCK_INFO_RESPONSE
    return response.control_code, response.parameter


async def is_waiting(client: Client) -> bool:
    """True if a command of the client waits for the lock of another one."""
    client.write(b"*OPC?")
    try:
        async with asyncio.timeout(0.05):
            await client.sync.reader.readexactly(18)
    except TimeoutError:
        return True
    return False


def run_with_clients(
    count: int, server_instrument: Instrument, test: Callable[[list[Client]], Awaitable[None]]
) -> None:
    async def main() -> None:
        async with running(server_instrument) as server:
            await test([await Client.open(server) for _ in range(count)])

    asyncio.run(main())


def test_exclusive_lock(instrument: Instrument) -> None:
    async def test(clients: list[Client]) -> None:
        first, second = clients
        assert await release(first) == ERROR
        assert await info(second) == (0, 0)
        assert await request(first) == SUCCESS
        assert await info(second) == (1, 1)
        assert await request(first) == ERROR
        assert await request(first, b"key") == ERROR
        assert await request(second) == FAILED
        assert await request(second, b"key") == FAILED
        assert await release(second) == ERROR
        assert await is_waiting(second)
        # The status is there for everyone
        assert await second.status(second.next_id) == 0
        assert not await is_waiting(first)
        assert await release(first, first.next_id - 2) == SUCCESS
        # Now the command that waited runs
        assert (await second.sync.receive()).payload == b"1\n"
        assert await info(second) == (0, 0)

    run_with_clients(2, instrument, test)


def test_shared_lock(instrument: Instrument) -> None:
    async def test(clients: list[Client]) -> None:
        first, second, third = clients
        assert await request(first, b"key") == SUCCESS
        assert await request(first, b"key") == ERROR
        assert await request(second, b"other") == FAILED
        assert await request(second, b"key") == SUCCESS
        assert await request(third) == FAILED
        assert await info(third) == (0, 2)
        assert not await is_waiting(first)
        assert not await is_waiting(second)
        assert await is_waiting(third)
        assert await release(first, first.next_id - 2) == SHARED_RELEASED
        assert await info(third) == (0, 1)
        assert await release(second, second.next_id - 2) == SHARED_RELEASED
        assert (await third.sync.receive()).payload == b"1\n"
        # Any key can be used again
        assert await request(third, b"other") == SUCCESS

    run_with_clients(3, instrument, test)


def test_both_locks(instrument: Instrument) -> None:
    async def test(clients: list[Client]) -> None:
        first, second, third = clients
        assert await request(first, b"key") == SUCCESS
        assert await request(second, b"key") == SUCCESS
        assert await request(first) == SUCCESS
        assert await info(third) == (1, 2)
        assert await request(first) == ERROR
        assert await request(second) == FAILED
        assert await is_waiting(second)
        assert await request(third, b"key") == SUCCESS
        assert await release(third) == SHARED_RELEASED
        assert await release(first) == SUCCESS
        assert (await second.sync.receive()).payload == b"1\n"
        assert await info(third) == (0, 2)
        assert await release(first) == SHARED_RELEASED
        assert await info(third) == (0, 1)

    run_with_clients(3, instrument, test)


def test_request_waits_until_the_lock_is_free(instrument: Instrument) -> None:
    async def test(clients: list[Client]) -> None:
        first, second = clients
        assert await request(first) == SUCCESS
        waiting = asyncio.create_task(second.asynchronous.receive())
        second.asynchronous.send(MessageType.ASYNC_LOCK, REQUEST, 5000)
        # A second request is an error, and the first one goes on
        second.asynchronous.send(MessageType.ASYNC_LOCK, REQUEST, 0)
        error = await waiting
        assert (error.type, error.control_code) == (MessageType.ERROR, ErrorCode.UNIDENTIFIED)
        assert await info(second) == (1, 1)
        assert await release(first) == SUCCESS
        response = await second.asynchronous.receive()
        assert response == Message(MessageType.ASYNC_LOCK_RESPONSE, SUCCESS)
        assert await request(first, milliseconds=20) == FAILED

    run_with_clients(2, instrument, test)


@pytest.mark.parametrize("is_abrupt", [False, True])
def test_locks_end_with_the_connection(instrument: Instrument, is_abrupt: bool) -> None:
    async def test(clients: list[Client]) -> None:
        first, second = clients
        assert await request(first, b"key") == SUCCESS
        assert await request(first) == SUCCESS
        for channel in first.sync, first.asynchronous:
            if is_abrupt:
                channel.writer.transport.abort()
            else:
                channel.writer.close()
        assert await request(second, milliseconds=5000) == SUCCESS
        assert await info(second) == (1, 1)

    run_with_clients(2, instrument, test)


def test_lock_is_kept_until_the_last_message_is_done(instrument: Instrument) -> None:
    async def test(clients: list[Client]) -> None:
        first, second = clients
        started, may_end = slow_command(instrument)
        assert await request(first) == SUCCESS
        # The release overtakes the command that it names
        first.asynchronous.send(MessageType.ASYNC_LOCK, RELEASE, first.next_id)
        assert await info(second) == (1, 1)
        first.write(b"SLOW?")
        await started.wait()
        assert await info(second) == (1, 1)
        may_end.set()
        response = await first.asynchronous.receive()
        assert response == Message(MessageType.ASYNC_LOCK_RESPONSE, SUCCESS)
        assert await info(second) == (0, 0)

    run_with_clients(2, instrument, test)


def test_release_after_the_message_numbers_start_again(instrument: Instrument) -> None:
    async def test(clients: list[Client]) -> None:
        [client] = clients
        client.next_id = 0xFFFFFFFE
        assert await request(client) == SUCCESS
        await client.query(b"*OPC?")
        await client.query(b"*OPC?", True)
        assert client.next_id == 2
        assert await release(client, 0) == SUCCESS

    run_with_clients(1, instrument, test)


def test_command_that_waits_for_the_lock_ends_with_its_client(instrument: Instrument) -> None:
    calls = record(instrument, "ON")

    async def test(clients: list[Client]) -> None:
        first, second = clients
        assert await request(first) == SUCCESS
        second.write(b"ON")
        second.sync.writer.close()
        second.asynchronous.writer.close()
        await second.sync.writer.wait_closed()
        assert await first.query(b"*OPC?") == b"1\n"
        await asyncio.sleep(0.05)
        assert await release(first, first.next_id - 2) == SUCCESS
        assert await first.query(b"*OPC?", True) == b"1\n"

    run_with_clients(2, instrument, test)
    assert calls == []


def test_device_clear_while_waiting_for_a_lock(instrument: Instrument) -> None:
    calls = record(instrument, "ON")

    async def test(clients: list[Client]) -> None:
        first, second = clients
        assert await request(first) == SUCCESS
        second.write(b"ON")
        second.asynchronous.send(MessageType.ASYNC_LOCK, REQUEST, 60_000)
        second.asynchronous.send(MessageType.ASYNC_DEVICE_CLEAR)
        response = await second.asynchronous.receive()
        assert response == Message(MessageType.ASYNC_LOCK_RESPONSE, FAILED)
        response = await second.asynchronous.receive()
        assert response == Message(MessageType.ASYNC_DEVICE_CLEAR_ACKNOWLEDGE)
        response = await second.sync.ask(MessageType.DEVICE_CLEAR_COMPLETE)
        assert response == Message(MessageType.DEVICE_CLEAR_ACKNOWLEDGE)
        assert await info(second) == (1, 1)
        assert await release(first) == SUCCESS
        second.next_id = 0xFFFFFF00
        assert await second.query(b"*OPC?") == b"1\n"

    run_with_clients(2, instrument, test)
    assert calls == []


def test_device_clear_keeps_locks_but_ends_a_release(instrument: Instrument) -> None:
    async def test(clients: list[Client]) -> None:
        first, second = clients
        for expected in (1, 1), (0, 0):
            if expected == (1, 1):
                assert await request(first) == SUCCESS
            else:
                # It waits for a message that never comes
                first.asynchronous.send(MessageType.ASYNC_LOCK, RELEASE, first.next_id)
            response = await first.asynchronous.ask(MessageType.ASYNC_DEVICE_CLEAR)
            assert response == Message(MessageType.ASYNC_DEVICE_CLEAR_ACKNOWLEDGE)
            response = await first.sync.ask(MessageType.DEVICE_CLEAR_COMPLETE)
            assert response == Message(MessageType.DEVICE_CLEAR_ACKNOWLEDGE)
            assert await info(second) == expected

    run_with_clients(2, instrument, test)


def test_release_without_a_lock() -> None:
    assert InstrumentLock().release(object()) == ERROR


def test_scpi_lock_ends_with_the_connection(instrument: Instrument) -> None:
    instrument.add_lock_commands()

    async def test(clients: list[Client]) -> None:
        first, second = clients
        assert await first.query(b"SYST:LOCK:REQ?") == b"1\n"
        assert await second.query(b"SYST:LOCK:REQ?") == b"0\n"
        first.sync.writer.close()
        while await second.query(b"SYST:LOCK:REQ?") == b"0\n":
            pass

    run_with_clients(2, instrument, test)
