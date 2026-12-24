import asyncio
import ssl
from pathlib import Path

import pytest
import trustme
from test_hislip_server import (
    FIRST_ID,
    IDENTITY,
    TIMEOUT,
    Channel,
    Client,
    Options,
    Tls,
    record,
    running,
    slow_command,
)

from lxi_host.hislip import ErrorCode, FatalErrorCode, HislipServer, Message, MessageType
from lxi_host.scpi import Context, Identity, Instrument, Questionable

BEFORE_FIRST_ID = FIRST_ID - 2
BUSY, SUCCESS, ERROR = 0, 1, 3
REQUIRED = 2


@pytest.fixture
def instrument() -> Instrument:
    return Instrument(Identity("Maker", "Model 1", "42", "1.0"))


@pytest.fixture
def options(files: tuple[Path, Path]) -> Options:
    return {"certificate": files[0], "key": files[1]}


async def switch(
    client: Client,
    message_type: MessageType,
    sent: int = BEFORE_FIRST_ID,
    received: int = BEFORE_FIRST_ID,
) -> int:
    """Ask for the start or the end of the encryption, and return the result."""
    response = await client.asynchronous.ask(message_type, 0, sent, received.to_bytes(4, "big"))
    assert response.type == message_type + 1
    return response.control_code


async def start_tls(client: Client, context: ssl.SSLContext, *ids: int) -> None:
    assert await switch(client, MessageType.ASYNC_START_TLS, *ids) == SUCCESS
    await Tls(client.asynchronous, context).start()
    client.sync.send(MessageType.START_TLS)
    await Tls(client.sync, context).start()


async def end_tls(client: Client, *ids: int) -> None:
    assert await switch(client, MessageType.ASYNC_END_TLS, *ids) == SUCCESS
    await client.asynchronous.get_tls().end()
    client.sync.send(MessageType.END_TLS)
    await client.sync.get_tls().end()


async def open_required(server: HislipServer) -> Client:
    """Open both channels of a server that can require encryption."""
    return await Client.open(server, version=0x0200)


async def open_client(server: HislipServer) -> Client:
    client = await open_required(server)
    assert client.response.control_code == 0
    return client


async def expect_fatal_error(client: Client) -> None:
    for channel in client.sync, client.asynchronous:
        error = await channel.receive()
        assert error.type is MessageType.FATAL_ERROR
        assert error.control_code == FatalErrorCode.SECURE_CONNECTION_FAILED


@pytest.mark.parametrize("version", [ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3])
def test_encryption_can_start_and_end(
    instrument: Instrument,
    options: Options,
    context: ssl.SSLContext,
    version: ssl.TLSVersion,
) -> None:
    context.minimum_version = context.maximum_version = version

    @instrument.command("LONG?")
    async def long(context: Context) -> str:
        return "x" * 300_000

    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            assert await client.query(b"*IDN?") == IDENTITY
            ids = (FIRST_ID, FIRST_ID)
            for _ in range(2):
                await start_tls(client, context, *ids)
                assert client.sync.get_tls().tls.version() == version.name.replace("v1_", "v1.")
                assert await client.query(b"*IDN?", True) == IDENTITY
                assert len(await client.query(b"LONG?", True)) == 300_001
                last = client.write(b"*CLS", True)
                assert await client.status(client.next_id) == 0
                await client.query(b"*OPC?")
                await end_tls(client, last + 2, last + 2)
                assert await client.query(b"*IDN?", True) == IDENTITY
                assert await client.status(client.next_id) == 0
                ids = (last + 4, last + 4)

    asyncio.run(main())


@pytest.mark.parametrize(("version", "feature"), [(0x0200, 1), (0x0101, 0)])
def test_server_announces_the_encryption(
    instrument: Instrument, options: Options, version: int, feature: int
) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            sync = await Channel.open(server)
            response = await sync.ask(MessageType.INITIALIZE, 0, version << 16)
            channel = await Channel.open(server)
            message = Message(MessageType.ASYNC_INITIALIZE, 0, response.parameter & 0xFFFF)
            channel.writer.write(bytes(message))
            assert await channel.receive() == Message(
                MessageType.ASYNC_INITIALIZE_RESPONSE, feature
            )

    asyncio.run(main())


def test_required_encryption(
    instrument: Instrument, options: Options, context: ssl.SSLContext
) -> None:
    async def main() -> None:
        async with running(instrument, **(options | {"require_encryption": True})) as server:
            client = await open_required(server)
            assert client.response.control_code == REQUIRED
            size = (1 << 20).to_bytes(8, "big")
            await client.asynchronous.ask(MessageType.ASYNC_MAXIMUM_MESSAGE_SIZE, payload=size)
            await start_tls(client, context)
            assert await client.query(b"*IDN?") == IDENTITY
            assert await switch(client, MessageType.ASYNC_END_TLS, FIRST_ID, FIRST_ID) == ERROR
            clear = await client.asynchronous.ask(MessageType.ASYNC_DEVICE_CLEAR)
            assert clear == Message(MessageType.ASYNC_DEVICE_CLEAR_ACKNOWLEDGE, REQUIRED)
            clear = await client.sync.ask(MessageType.DEVICE_CLEAR_COMPLETE)
            assert clear == Message(MessageType.DEVICE_CLEAR_ACKNOWLEDGE, REQUIRED)

    asyncio.run(main())


@pytest.mark.parametrize("name", ["sync", "asynchronous"])
def test_nothing_works_before_a_required_encryption(
    instrument: Instrument, options: Options, name: str
) -> None:
    calls = record(instrument, "TEST")

    async def main() -> None:
        async with running(instrument, **(options | {"require_encryption": True})) as server:
            client = await open_required(server)
            if name == "sync":
                client.write(b"TEST")
            else:
                client.asynchronous.send(MessageType.ASYNC_LOCK_INFO)
            await expect_fatal_error(client)

    asyncio.run(main())
    assert calls == []


def test_required_encryption_needs_version_2(instrument: Instrument, options: Options) -> None:
    async def main() -> None:
        async with running(instrument, **(options | {"require_encryption": True})) as server:
            channel = await Channel.open(server)
            error = await channel.ask(MessageType.INITIALIZE, 0, 0x0101 << 16)
            assert error.type is MessageType.FATAL_ERROR
            assert error.control_code == FatalErrorCode.SECURE_CONNECTION_FAILED

    asyncio.run(main())


def test_switch_waits_for_commands_and_answers(
    instrument: Instrument, options: Options, context: ssl.SSLContext
) -> None:
    async def main() -> None:
        started, release = slow_command(instrument)
        async with running(instrument, **options) as server:
            client = await open_client(server)
            start = MessageType.ASYNC_START_TLS
            message_id = client.write(b"SLOW?")
            # The message may still be on its way
            assert await switch(client, start, message_id + 2) == BUSY
            await started.wait()
            assert await switch(client, start, message_id) == BUSY
            release.set()
            await client.sync.receive()
            # The client has not read the answer yet
            assert await switch(client, start, message_id) == BUSY
            await client.asynchronous.ask(MessageType.ASYNC_DEVICE_CLEAR)
            assert await switch(client, start) == BUSY
            await client.sync.ask(MessageType.DEVICE_CLEAR_COMPLETE)
            client.next_id = FIRST_ID
            await start_tls(client, context)
            assert await client.query(b"*IDN?") == IDENTITY

    asyncio.run(main())


def test_switches_that_are_not_possible(
    instrument: Instrument, options: Options, context: ssl.SSLContext
) -> None:
    async def main() -> None:
        async with running(instrument) as server:
            client = await open_client(server)
            assert await switch(client, MessageType.ASYNC_START_TLS) == ERROR
        async with running(instrument, **options) as server:
            client = await open_client(server)
            assert await switch(client, MessageType.ASYNC_END_TLS) == ERROR
            error = await client.asynchronous.ask(MessageType.ASYNC_START_TLS, payload=b"1")
            assert (error.type, error.control_code) == (MessageType.ERROR, ErrorCode.UNIDENTIFIED)
            for message_type in MessageType.START_TLS, MessageType.END_TLS:
                error = await client.sync.ask(message_type)
                assert error.control_code == ErrorCode.UNKNOWN_MESSAGE_TYPE
            await start_tls(client, context)
            assert await switch(client, MessageType.ASYNC_START_TLS) == ERROR
            assert await client.query(b"*IDN?") == IDENTITY

    asyncio.run(main())


def test_other_messages_during_the_switch(
    instrument: Instrument, options: Options, context: ssl.SSLContext
) -> None:
    calls = record(instrument, "TEST")

    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            assert await switch(client, MessageType.ASYNC_START_TLS) == SUCCESS
            await Tls(client.asynchronous, context).start()
            # The switch is not complete yet
            assert await switch(client, MessageType.ASYNC_END_TLS) == BUSY
            client.write(b"TEST")
            await expect_fatal_error(client)

    asyncio.run(main())
    assert calls == []


def test_service_request_during_the_switch(
    instrument: Instrument, options: Options, context: ssl.SSLContext
) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            await client.query(b"*CLS;*SRE 8;STAT:QUES:ENAB 1;*OPC?")
            ids = (FIRST_ID, FIRST_ID)
            assert await switch(client, MessageType.ASYNC_START_TLS, *ids) == SUCCESS
            instrument.questionable.set(Questionable.VOLTAGE)
            await Tls(client.asynchronous, context).start()
            request = await client.asynchronous.receive()
            assert request == Message(MessageType.ASYNC_SERVICE_REQUEST, 8 + 64)

    asyncio.run(main())


def test_message_directly_after_the_end(
    instrument: Instrument, options: Options, context: ssl.SSLContext
) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            await start_tls(client, context)
            assert await switch(client, MessageType.ASYNC_END_TLS) == SUCCESS
            await client.asynchronous.get_tls().end()
            client.sync.send(MessageType.END_TLS)
            tls = client.sync.get_tls()
            with pytest.raises(ssl.SSLWantReadError):
                tls.tls.unwrap()
            query = bytes(Message(MessageType.DATA_END, 0, FIRST_ID, b"*IDN?"))
            # One part comes with the end of the encryption, and the other one later
            tls.writer.write(tls.outgoing.read() + query[:20])
            await tls.end()
            client.sync.writer.write(query[20:])
            assert (await client.sync.receive()).payload == IDENTITY

            # The connection can also end there
            client.sync.writer.write(b"HS")
            client.sync.writer.write_eof()
            assert await client.sync.reader.read() == b""

    asyncio.run(main())


@pytest.mark.parametrize("name", ["sync", "asynchronous"])
def test_failed_handshake_ends_the_connection(
    instrument: Instrument, options: Options, context: ssl.SSLContext, name: str
) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            assert await switch(client, MessageType.ASYNC_START_TLS) == SUCCESS
            if name == "sync":
                await Tls(client.asynchronous, context).start()
                client.sync.send(MessageType.START_TLS)
            channel = getattr(client, name)
            # It looks like TLS, but the content is wrong
            channel.writer.write(b"\x16\x03\x01\x00\x05Hello")
            # The client only gets the reason, in the form of a TLS alert
            alert = await channel.reader.read()
            assert (alert[0], len(alert)) == (21, 7)
            # The server still works
            assert await (await open_client(server)).query(b"*IDN?") == IDENTITY

    asyncio.run(main())


def test_client_does_not_trust_the_certificate(instrument: Instrument, options: Options) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            assert await switch(client, MessageType.ASYNC_START_TLS) == SUCCESS
            with pytest.raises(ssl.SSLCertVerificationError):
                await Tls(client.asynchronous, ssl.create_default_context()).start()
            assert await client.asynchronous.reader.read() == b""

    asyncio.run(main())


def test_client_does_not_start_the_handshake(
    instrument: Instrument, options: Options, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("lxi_host.hislip.channel._TLS_TIMEOUT", 0.05)

    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            assert await switch(client, MessageType.ASYNC_START_TLS) == SUCCESS
            assert await client.asynchronous.reader.read() == b""

    asyncio.run(main())


@pytest.mark.parametrize("sent", [b"", b"HS"])
@pytest.mark.parametrize("says_goodbye", [True, False])
def test_client_closes_an_encrypted_connection(
    instrument: Instrument,
    options: Options,
    context: ssl.SSLContext,
    caplog: pytest.LogCaptureFixture,
    sent: bytes,
    says_goodbye: bool,
) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            await start_tls(client, context)
            tls = client.sync.get_tls()
            if sent:
                tls.write(sent)
            if says_goodbye:
                await tls.run(tls.tls.unwrap)
            else:
                tls.writer.write_eof()
            # Until the server closes the connection too
            await tls.reader.read()

    asyncio.run(main())
    assert not [record for record in caplog.records if record.levelname == "ERROR"]


def test_wrong_options(instrument: Instrument, files: tuple[Path, Path], tmp_path: Path) -> None:
    certificate, key = files
    with pytest.raises(ValueError, match="belong together"):
        HislipServer({"hislip0": instrument}, certificate=certificate)
    with pytest.raises(ValueError, match="needs a certificate"):
        HislipServer({"hislip0": instrument}, require_encryption=True)
    server = HislipServer({}, "127.0.0.1", 0, certificate=tmp_path / "missing", key=key)
    with pytest.raises(FileNotFoundError):
        asyncio.run(asyncio.wait_for(server.start(), TIMEOUT))


def read_descriptors(message: Message) -> dict[int, bytes]:
    assert message.type is MessageType.GET_DESCRIPTORS_RESPONSE
    data, descriptors = message.payload, {}
    while data:
        end = 3 + int.from_bytes(data[:2], "big")
        descriptors[data[2]], data = data[3:end], data[end:]
    return descriptors


@pytest.mark.parametrize("name", ["sync", "asynchronous"])
def test_descriptors(
    instrument: Instrument, options: Options, context: ssl.SSLContext, name: str
) -> None:
    async def main() -> None:
        async with running(instrument) as server:
            client = await open_client(server)
            channel = getattr(client, name)
            assert read_descriptors(await channel.ask(MessageType.GET_DESCRIPTORS)) == {}
            await switch(client, MessageType.ASYNC_START_TLS)
            descriptors = read_descriptors(await channel.ask(MessageType.GET_DESCRIPTORS))
            assert descriptors == {2: b"The connection is not able to encrypt"}

        async with running(instrument, **(options | {"require_encryption": True})) as server:
            client = await open_required(server)
            channel = getattr(client, name)
            descriptors = read_descriptors(await channel.ask(MessageType.GET_DESCRIPTORS))
            assert descriptors == {0: b"\3\3\3\4", 1: ssl.OPENSSL_VERSION.encode()}
            await start_tls(client, context)
            await switch(client, MessageType.ASYNC_END_TLS)
            descriptors = read_descriptors(await channel.ask(MessageType.GET_DESCRIPTORS))
            assert descriptors[2] == b"The connection is encrypted by requirement"

    asyncio.run(main())


def test_reload_certificate(
    instrument: Instrument, authority: trustme.CA, context: ssl.SSLContext, tmp_path: Path
) -> None:
    paths: Options = {"certificate": tmp_path / "device.crt", "key": tmp_path / "device.key"}

    def write() -> bytes:
        certificate = authority.issue_cert("127.0.0.1")
        certificate.cert_chain_pems[0].write_to_path(paths["certificate"])
        certificate.private_key_pem.write_to_path(paths["key"])
        return ssl.PEM_cert_to_DER_cert(paths["certificate"].read_text())

    async def read_certificates(client: Client) -> set[bytes | None]:
        await start_tls(client, context)
        return {c.get_tls().tls.getpeercert(True) for c in (client.sync, client.asynchronous)}

    async def main() -> None:
        first = write()
        async with running(instrument, **paths) as server:
            before = await open_client(server)
            second = write()
            server.reload_certificate()
            after = await open_client(server)
            # A client that was there before gets the old certificate for both channels
            assert await read_certificates(before) == {first}
            assert await read_certificates(after) == {second}
            # Files that are not valid change nothing
            paths["certificate"].write_text("nonsense")
            with pytest.raises(OSError):
                server.reload_certificate()
            assert await read_certificates(await open_client(server)) == {second}

    asyncio.run(main())
    with pytest.raises(RuntimeError, match="no certificate"):
        HislipServer({}).reload_certificate()
