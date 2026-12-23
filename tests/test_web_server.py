import asyncio
import http.client
import signal
import ssl

import pytest
import trustme

from lxi_host.identification import Identification, NetworkInterface
from lxi_host.web import WebApp
from lxi_host.web.server import WebServer


@pytest.fixture(scope="module")
def authority():
    return trustme.CA()


@pytest.fixture(scope="module")
def files(authority, tmp_path_factory):
    folder = tmp_path_factory.mktemp("certificate")
    certificate = authority.issue_cert("127.0.0.1")
    certificate.cert_chain_pems[0].write_to_path(folder / "device.crt")
    certificate.private_key_pem.write_to_path(folder / "device.key")
    return folder / "device.crt", folder / "device.key"


@pytest.fixture
def client_context(authority):
    context = ssl.create_default_context()
    authority.configure_trust(context)
    return context


def identify():
    return Identification("Maker", "Model 1", "42", "1.0", [NetworkInterface()])


async def get(port, path, context):
    def request():
        connection = http.client.HTTPSConnection("127.0.0.1", port, timeout=10, context=context)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, response.version, response.read(), connection.sock.version()
        finally:
            connection.close()

    return await asyncio.to_thread(request)


def test_pages_with_https(files, client_context):
    async def main():
        server = WebServer(WebApp(identify), *files, "127.0.0.1", 0)
        handler = signal.getsignal(signal.SIGINT)
        await server.start()
        try:
            # Ctrl+C still belongs to the program
            assert signal.getsignal(signal.SIGINT) is handler
            status, version, body, _ = await get(server.port, "/lxi", client_context)
            assert (status, version) == (200, 11)
            assert b"Model 1" in body
            _, _, body, _ = await get(server.port, "/lxi/identification", client_context)
            assert f"https://127.0.0.1:{server.port}/lxi/schemas/".encode() in body
        finally:
            await server.close()
        with pytest.raises(OSError):
            await get(server.port, "/lxi", client_context)

    asyncio.run(main())


def test_tls_versions(files, client_context):
    async def main():
        server = WebServer(WebApp(identify), *files, "127.0.0.1", 0)
        assert server._create_ssl_context().minimum_version is ssl.TLSVersion.TLSv1_2
        await server.start()
        try:
            assert (await get(server.port, "/lxi", client_context))[3] == "TLSv1.3"
            client_context.maximum_version = ssl.TLSVersion.TLSv1_2
            assert (await get(server.port, "/lxi", client_context))[3] == "TLSv1.2"
        finally:
            await server.close()

    asyncio.run(main())


def test_close_ends_idle_connections_and_the_port_is_free_again(files, client_context):
    async def main():
        server = WebServer(WebApp(identify), *files, "127.0.0.1", 0)
        await server.start()
        port = server.port
        reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client_context)
        async with asyncio.timeout(4):
            await server.close()
            assert await reader.read() == b""
        writer.close()
        await server.close()
        again = WebServer(WebApp(identify), *files, "127.0.0.1", port)
        await again.start()
        await again.close()

    asyncio.run(main())


def test_start_errors(files, tmp_path):
    async def main():
        server = WebServer(WebApp(identify), *files, "127.0.0.1", 0)
        await server.start()
        try:
            with pytest.raises(RuntimeError):
                await server.start()
            with pytest.raises(OSError):
                await WebServer(WebApp(identify), *files, "127.0.0.1", server.port).start()
            with pytest.raises(OSError):
                await WebServer(WebApp(identify), tmp_path / "missing", files[1]).start()
        finally:
            await server.close()

    asyncio.run(main())


def test_application_that_can_not_start(files):
    async def app(scope, receive, send):
        await receive()
        await send({"type": "lifespan.startup.failed", "message": "broken"})

    async def main():
        server = WebServer(app, *files, "127.0.0.1", 0)
        with pytest.raises(RuntimeError, match="could not start"):
            await server.start()
        await server.close()

    asyncio.run(main())
