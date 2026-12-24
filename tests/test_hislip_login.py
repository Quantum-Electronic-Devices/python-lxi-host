import asyncio
import ssl
from pathlib import Path

import pytest
from test_hislip_encryption import (
    end_tls,
    expect_fatal_error,
    open_client,
    open_required,
    start_tls,
    switch,
)
from test_hislip_server import FIRST_ID, Client, Options, running, slow_command

from lxi_host.hislip import ErrorCode, HislipServer, Message, MessageType
from lxi_host.scpi import Context, Identity, Instrument

START = MessageType.AUTHENTICATION_START
EXCHANGE = MessageType.AUTHENTICATION_EXCHANGE
GOOD = b"\0J\xc3\xbcrgen\0s\xc3\xa4cret"


@pytest.fixture
def instrument() -> Instrument:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))

    @instrument.command("USER?")
    async def user(context: Context) -> str:
        return str(context.user).encode("unicode-escape").decode()

    return instrument


@pytest.fixture(autouse=True)
def short_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lxi_host.hislip.server._REFUSAL_DELAY", 0.05)


async def check_password(user: str, password: str) -> bool:
    if user == "error":
        raise ValueError("No database")
    return (user, password) == ("Jürgen", "säcret")


@pytest.fixture
def options(files: tuple[Path, Path]) -> Options:
    return {"certificate": files[0], "key": files[1], "check_password": check_password}


async def log_in(client: Client, mechanism: bytes, data: bytes) -> Message:
    client.sync.send(START, payload=mechanism)
    return await client.sync.ask(EXCHANGE, payload=data)


async def get_mechanisms(client: Client) -> bytes:
    response = await client.sync.ask(MessageType.GET_SASL_MECHANISM_LIST)
    assert response.type is MessageType.GET_SASL_MECHANISM_LIST_RESPONSE
    return response.payload


def test_login(instrument: Instrument, options: Options, context: ssl.SSLContext) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            client, other = await open_client(server), await open_client(server)
            await start_tls(client, context)
            assert await get_mechanisms(client) == b"PLAIN ANONYMOUS"
            assert await client.query(b"USER?", True) == b"None\n"
            assert await log_in(client, b"PLAIN", GOOD) == Message(
                MessageType.AUTHENTICATION_RESULT, 1
            )
            assert await client.query(b"USER?", True) == b"J\\xfcrgen\n"
            # Only this client has logged in
            assert await other.query(b"USER?") == b"None\n"
            # The same user may be given twice
            await log_in(client, b"PLAIN", b"J\xc3\xbcrgen" + GOOD)
            assert await client.query(b"USER?", True) == b"J\\xfcrgen\n"

            # The login ends with the encryption
            await end_tls(client, client.next_id - 2, client.next_id - 2)
            assert await client.query(b"USER?", True) == b"None\n"

    asyncio.run(main())


def test_anonymous_login(instrument: Instrument, options: Options, context: ssl.SSLContext) -> None:
    del options["check_password"]

    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            await start_tls(client, context)
            assert await get_mechanisms(client) == b"ANONYMOUS"
            result = await log_in(client, b"ANONYMOUS", b"someone@example.com")
            assert result.control_code == 1
            assert await client.query(b"USER?") == b"None\n"

    asyncio.run(main())


@pytest.mark.parametrize(
    ("data", "text"),
    [
        (b"\0J\xc3\xbcrgen\0wrong", b"Wrong user name or password"),
        (b"\0nobody\0s\xc3\xa4cret", b"Wrong user name or password"),
        (b"admin" + GOOD, b"Users can't act for someone else"),
        (b"\0error\0x", b"The password could not be checked"),
    ],
)
def test_refused_login(
    instrument: Instrument, options: Options, context: ssl.SSLContext, data: bytes, text: bytes
) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            await start_tls(client, context)
            await log_in(client, b"PLAIN", GOOD)
            loop = asyncio.get_running_loop()
            start = loop.time()
            result = await log_in(client, b"PLAIN", data)
            assert result == Message(MessageType.AUTHENTICATION_RESULT, 0, payload=text)
            assert loop.time() - start > 0.04
            # The login before is not valid any more
            assert await client.query(b"USER?", True) == b"None\n"
            # The next try can be better
            assert (await log_in(client, b"PLAIN", GOOD)).control_code == 1

    asyncio.run(main())


@pytest.mark.parametrize(
    ("mechanism", "data"),
    [
        (b"PLAIN", b""),
        (b"PLAIN", b"user\0password"),
        (b"PLAIN", b"\0user\0pass\0word"),
        (b"PLAIN", b"\0\0password"),
        (b"PLAIN", b"\0user\0"),
        (b"PLAIN", b"\0user\0" + b"x" * 256),
        (b"PLAIN", b"\0\xff\0password"),
        (b"ANONYMOUS", b"x" * 256),
        (b"ANONYMOUS", b"\xff"),
    ],
)
def test_malformed_login(
    instrument: Instrument, options: Options, context: ssl.SSLContext, mechanism: bytes, data: bytes
) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            await start_tls(client, context)
            client.sync.send(START, payload=mechanism)
            client.sync.send(EXCHANGE, payload=data)
            await expect_fatal_error(client)

    asyncio.run(main())


def test_wrong_order(instrument: Instrument, options: Options, context: ssl.SSLContext) -> None:
    async def main() -> None:
        started, release = slow_command(instrument)
        async with running(instrument, **options) as server:
            client = await open_client(server)
            # A password must not be sent without encryption
            error = await client.sync.ask(START, payload=b"PLAIN")
            assert error.control_code == ErrorCode.UNKNOWN_MESSAGE_TYPE
            await start_tls(client, context)
            error = await client.sync.ask(START, payload=b"EXTERNAL")
            assert (error.type, error.control_code) == (
                MessageType.ERROR,
                ErrorCode.AUTHENTICATION_FAILED,
            )
            client.sync.send(EXCHANGE, payload=GOOD)
            await expect_fatal_error(client)

            client = await open_client(server)
            await start_tls(client, context)
            client.write(b"SLOW?")
            await started.wait()
            client.sync.send(START, payload=b"PLAIN")
            await expect_fatal_error(client)
            release.set()

    asyncio.run(main())


def test_required_login(instrument: Instrument, options: Options, context: ssl.SSLContext) -> None:
    async def main() -> None:
        async with running(instrument, **(options | {"require_login": True})) as server:
            client = await open_required(server)
            # A required login needs encryption
            assert client.response.control_code == 2
            await start_tls(client, context)
            assert await get_mechanisms(client) == b"PLAIN"
            await log_in(client, b"PLAIN", GOOD)
            assert await client.query(b"USER?") == b"J\\xfcrgen\n"
            assert await client.status(client.next_id) == 0
            assert await switch(client, MessageType.ASYNC_END_TLS, FIRST_ID, FIRST_ID) == 3

            for name in "sync", "asynchronous":
                client = await open_required(server)
                await start_tls(client, context)
                getattr(client, name).send(
                    MessageType.TRIGGER if name == "sync" else MessageType.ASYNC_LOCK
                )
                await expect_fatal_error(client)

    asyncio.run(main())


def test_wrong_options(instrument: Instrument, files: tuple[Path, Path]) -> None:
    with pytest.raises(ValueError, match="with it a certificate"):
        HislipServer({"hislip0": instrument}, check_password=check_password)
    with pytest.raises(ValueError, match="needs a password check"):
        HislipServer(
            {"hislip0": instrument}, certificate=files[0], key=files[1], require_login=True
        )
