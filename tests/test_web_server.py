import asyncio
import http.client
import signal
import socket
import ssl
from pathlib import Path

import h2.connection
import h2.events
import pytest
import trustme

from lxi_host.identification import Identification, NetworkInterface
from lxi_host.web import WebApp
from lxi_host.web.app import Send
from lxi_host.web.forms import Message, Receive
from lxi_host.web.server import WebServer


@pytest.fixture
def client_context(authority: trustme.CA) -> ssl.SSLContext:
    context = ssl.create_default_context()
    authority.configure_trust(context)
    return context


def identify() -> Identification:
    return Identification("Maker", "Model 1", "42", "1.0", [NetworkInterface()])


async def get(
    port: int, path: str, context: ssl.SSLContext, host: str = "127.0.0.1"
) -> tuple[int, int, bytes, str | None]:
    def request() -> tuple[int, int, bytes, str | None]:
        connection = http.client.HTTPSConnection(host, port, timeout=10, context=context)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            assert isinstance(connection.sock, ssl.SSLSocket)
            return response.status, response.version, response.read(), connection.sock.version()
        finally:
            connection.close()

    return await asyncio.to_thread(request)


def test_pages_with_https(files: tuple[Path, Path], client_context: ssl.SSLContext) -> None:
    async def main() -> None:
        server = WebServer(WebApp(identify), *files, "127.0.0.1", 0, redirect_port=0)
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


def test_tls_versions(files: tuple[Path, Path], client_context: ssl.SSLContext) -> None:
    async def main() -> None:
        server = WebServer(WebApp(identify), *files, "127.0.0.1", 0, redirect_port=0)
        assert server._create_ssl_context().minimum_version is ssl.TLSVersion.TLSv1_2
        await server.start()
        try:
            assert (await get(server.port, "/lxi", client_context))[3] == "TLSv1.3"
            client_context.maximum_version = ssl.TLSVersion.TLSv1_2
            assert (await get(server.port, "/lxi", client_context))[3] == "TLSv1.2"
        finally:
            await server.close()

    asyncio.run(main())


def test_close_ends_idle_connections_and_the_port_is_free_again(
    files: tuple[Path, Path], client_context: ssl.SSLContext
) -> None:
    async def main() -> None:
        server = WebServer(WebApp(identify), *files, "127.0.0.1", 0, redirect_port=0)
        await server.start()
        port = server.port
        reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client_context)
        async with asyncio.timeout(4):
            await server.close()
            assert await reader.read() == b""
        writer.close()
        await server.close()
        again = WebServer(WebApp(identify), *files, "127.0.0.1", port, redirect_port=0)
        await again.start()
        await again.close()

    asyncio.run(main())


def test_start_errors(files: tuple[Path, Path], tmp_path: Path) -> None:
    async def main() -> None:
        server = WebServer(WebApp(identify), *files, "127.0.0.1", 0, redirect_port=0)
        await server.start()
        try:
            with pytest.raises(RuntimeError):
                await server.start()
            with pytest.raises(OSError):
                await WebServer(
                    WebApp(identify), *files, "127.0.0.1", server.port, redirect_port=0
                ).start()
            with pytest.raises(OSError):
                await WebServer(WebApp(identify), tmp_path / "missing", files[1]).start()
        finally:
            await server.close()

    asyncio.run(main())


def test_application_that_can_not_start(files: tuple[Path, Path]) -> None:
    async def app(scope: Message, receive: Receive, send: Send) -> None:
        await receive()
        await send({"type": "lifespan.startup.failed", "message": "broken"})

    async def main() -> None:
        server = WebServer(app, *files, "127.0.0.1", 0, redirect_port=0)
        with pytest.raises(RuntimeError, match="could not start"):
            await server.start()
        await server.close()

    asyncio.run(main())


async def get_redirect(
    port: int, target: str, host: str | None = "127.0.0.1:80", method: str = "GET"
) -> tuple[int | str, ...]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    header = f"Host: {host}\r\n" if host else ""
    version = "1.1" if host else "1.0"
    writer.write(f"{method} {target} HTTP/{version}\r\n{header}Connection: close\r\n\r\n".encode())
    answer = (await reader.read()).decode()
    writer.close()
    status = int(answer.split()[1])
    location = [line[10:] for line in answer.split("\r\n") if line.lower().startswith("location: ")]
    return status, *location


def test_http_leads_to_https(files: tuple[Path, Path], client_context: ssl.SSLContext) -> None:
    async def main() -> None:
        server = WebServer(WebApp(identify), *files, "127.0.0.1", 0, redirect_port=0)
        await server.start()
        try:
            port, base = server.redirect_port, f"https://127.0.0.1:{server.port}"
            assert port is not None
            assert await get_redirect(port, "/lxi") == (307, f"{base}/lxi")
            assert await get_redirect(port, "/a%20b?c=%C3%A4&d") == (
                307,
                f"{base}/a%20b?c=%C3%A4&d",
            )
            assert await get_redirect(port, "//evil.com") == (307, f"{base}//evil.com")
            assert await get_redirect(port, "/lxi", "device.local") == (
                307,
                f"https://device.local:{server.port}/lxi",
            )
            assert await get_redirect(port, "/lxi", "[fe80::1]:80") == (
                307,
                f"https://[fe80::1]:{server.port}/lxi",
            )
            assert await get_redirect(port, "/lxi", None) == (400,)
            assert await get_redirect(port, "/lxi", "a@b") == (400,)
        finally:
            await server.close()
        with pytest.raises(OSError):
            await get_redirect(port, "/lxi")

    asyncio.run(main())


def test_https_does_not_start_without_the_redirect(files: tuple[Path, Path]) -> None:
    async def main() -> None:
        with socket.create_server(("127.0.0.1", 0)) as other:
            with socket.create_server(("127.0.0.1", 0)) as free:
                port = free.getsockname()[1]
            server = WebServer(
                WebApp(identify),
                *files,
                "127.0.0.1",
                port,
                redirect_port=other.getsockname()[1],
            )
            with pytest.raises(OSError):
                await server.start()
            # The port for HTTPS is free again
            socket.create_server(("127.0.0.1", port)).close()
        server = WebServer(WebApp(identify), *files, "127.0.0.1", 0, redirect_port=None)
        await server.start()
        assert server.redirect_port is None
        await server.close()

    asyncio.run(main())


async def get_with_http2(port: int, path: str, context: ssl.SSLContext) -> tuple[int, bytes]:
    """Send a request with a client that is independent of the server. Return status and body."""
    context.set_alpn_protocols(["h2"])
    reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=context)
    assert writer.get_extra_info("ssl_object").selected_alpn_protocol() == "h2"
    connection = h2.connection.H2Connection()
    connection.initiate_connection()
    headers = {":method": "GET", ":path": path, ":scheme": "https", ":authority": "127.0.0.1"}
    connection.send_headers(1, list(headers.items()), end_stream=True)
    status, body, is_complete = 0, b"", False
    while not is_complete:
        writer.write(connection.data_to_send())
        for event in connection.receive_data(await reader.read(65536)):
            if isinstance(event, h2.events.ResponseReceived):
                status = int(dict(event.headers)[b":status"])
            elif isinstance(event, h2.events.DataReceived):
                body += event.data
            elif isinstance(event, h2.events.StreamEnded):
                is_complete = True
    writer.close()
    return status, body


def test_http2(files: tuple[Path, Path], client_context: ssl.SSLContext) -> None:
    async def main() -> None:
        server = WebServer(WebApp(identify), *files, "127.0.0.1", 0, redirect_port=None, http2=True)
        await server.start()
        try:
            async with asyncio.timeout(10):
                # HTTP/1.1 still works
                status, version, _, _ = await get(server.port, "/lxi", client_context)
                assert (status, version) == (200, 11)
                status, body = await get_with_http2(server.port, "/lxi", client_context)
                assert status == 200
                assert b"Model 1" in body
                status, body = await get_with_http2(
                    server.port, "/lxi/identification", client_context
                )
                assert status == 200
                assert b"https://127.0.0.1/lxi/schemas/" in body
        finally:
            await server.close()

    asyncio.run(main())


@pytest.mark.parametrize("http2", [False, True])
def test_reload_certificate(
    authority: trustme.CA, client_context: ssl.SSLContext, tmp_path: Path, http2: bool
) -> None:
    paths = tmp_path / "device.crt", tmp_path / "device.key"

    def write(key_type: trustme.KeyType) -> bytes:
        certificate = authority.issue_cert("127.0.0.1", key_type=key_type)
        certificate.cert_chain_pems[0].write_to_path(paths[0])
        certificate.private_key_pem.write_to_path(paths[1])
        return ssl.PEM_cert_to_DER_cert(paths[0].read_text())

    async def connect(port: int) -> tuple[asyncio.StreamWriter, bytes, str]:
        reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client_context)
        connection = writer.get_extra_info("ssl_object")
        return writer, connection.getpeercert(True), connection.selected_alpn_protocol()

    async def main() -> None:
        client_context.set_alpn_protocols(["h2", "http/1.1"])
        protocol = "h2" if http2 else "http/1.1"
        first = write(trustme.KeyType.ECDSA)
        server = WebServer(
            WebApp(identify), *paths, "127.0.0.1", 0, redirect_port=None, http2=http2
        )
        server.reload_certificate()  # Changes nothing before the start
        await server.start()
        writers = []
        try:
            writer, *result = await connect(server.port)
            writers.append(writer)
            assert result == [first, protocol]
            # Also with a key of another kind
            second = write(trustme.KeyType.RSA)
            server.reload_certificate()
            writer, *result = await connect(server.port)
            writers.append(writer)
            assert result == [second, protocol]
            # Files that are not valid change nothing
            paths[0].write_text("nonsense")
            with pytest.raises(OSError):
                server.reload_certificate()
            writer, *result = await connect(server.port)
            writers.append(writer)
            assert result == [second, protocol]
        finally:
            for writer in writers:
                writer.close()
            await server.close()

    asyncio.run(main())


def test_several_addresses(
    files: tuple[Path, Path], client_context: ssl.SSLContext, addresses: list[str]
) -> None:
    async def main() -> None:
        server = WebServer(WebApp(identify), *files, addresses, 0, redirect_port=None)
        await server.start()
        try:
            for host in addresses:
                assert (await get(server.port, "/lxi", client_context, host))[0] == 200
        finally:
            await server.close()

    asyncio.run(main())
