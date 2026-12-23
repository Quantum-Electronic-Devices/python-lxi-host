import asyncio
import ssl

import pytest
import trustme

from lxi_host import _server
from lxi_host.scpi import Identity, Instrument, TcpServer

IDENTITY = b"Maker,Model 1,42,1.0\n"


@pytest.fixture
def instrument():
    return Instrument(Identity("Maker", "Model 1", "42", "1.0"))


@pytest.fixture
def context(authority):
    context = ssl.create_default_context()
    authority.configure_trust(context)
    return context


def run(server, main):
    async def with_server():
        await server.start()
        try:
            async with asyncio.timeout(10):
                await main()
        finally:
            await server.close()

    asyncio.run(with_server())


async def ask_identity(server, context):
    """Return the answer and the certificate of the server."""
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port, ssl=context)
    writer.write(b"*IDN?\n")
    answer = await reader.readline()
    certificate = writer.get_extra_info("ssl_object").getpeercert(True)
    writer.close()
    return answer, certificate


def test_encrypted_connection(instrument, files, context):
    server = TcpServer(instrument, "127.0.0.1", 0, certificate=files[0], key=files[1])

    async def main():
        # A client without encryption gets no answer, and does not disturb the others
        reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
        writer.write(b"*IDN?\n")
        try:
            assert IDENTITY not in await reader.read()
        except ConnectionError:
            pass
        writer.close()
        assert (await ask_identity(server, context))[0] == IDENTITY

    run(server, main)


def test_reload_certificate(instrument, authority, context, tmp_path):
    paths = tmp_path / "device.crt", tmp_path / "device.key"

    def write(key_type):
        certificate = authority.issue_cert("127.0.0.1", key_type=key_type)
        certificate.cert_chain_pems[0].write_to_path(paths[0])
        certificate.private_key_pem.write_to_path(paths[1])
        return ssl.PEM_cert_to_DER_cert(paths[0].read_text())

    first = write(trustme.KeyType.ECDSA)
    server = TcpServer(instrument, "127.0.0.1", 0, certificate=paths[0], key=paths[1])
    server.reload_certificate()  # Changes nothing before the start

    async def main():
        assert await ask_identity(server, context) == (IDENTITY, first)
        # Also with a key of another kind
        second = write(trustme.KeyType.RSA)
        server.reload_certificate()
        assert await ask_identity(server, context) == (IDENTITY, second)
        # Files that are not valid change nothing
        paths[0].write_text("nonsense")
        with pytest.raises(OSError):
            server.reload_certificate()
        assert await ask_identity(server, context) == (IDENTITY, second)

    run(server, main)


def test_close_during_the_handshake(instrument, files, context, monkeypatch):
    """Clients can't connect any more, and one that says nothing can't hold up the end."""
    monkeypatch.setattr(_server, "_HANDSHAKE_TIMEOUT", 0.5)
    server = TcpServer(instrument, "127.0.0.1", 0, certificate=files[0], key=files[1])

    async def main():
        _, silent = await asyncio.open_connection("127.0.0.1", server.port)
        reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
        await ask_identity(server, context)  # Now the server has accepted the other two
        closing = asyncio.create_task(server.close())
        await asyncio.sleep(0)
        with pytest.raises(OSError):
            await writer.start_tls(context, server_hostname="127.0.0.1")
            writer.write(b"*IDN?\n")
            assert await reader.readline() == b""
            raise ConnectionResetError
        await closing
        writer.close()
        silent.close()

    run(server, main)


def test_wrong_certificate(instrument, files, tmp_path):
    with pytest.raises(RuntimeError, match="no certificate"):
        TcpServer(instrument).reload_certificate()
    with pytest.raises(ValueError, match="belong together"):
        TcpServer(instrument, certificate=files[0])
    server = TcpServer(instrument, "127.0.0.1", 0, certificate=tmp_path / "missing", key=files[1])
    with pytest.raises(OSError):
        asyncio.run(server.start())
