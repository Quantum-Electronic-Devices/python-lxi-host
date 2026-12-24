import asyncio
import ssl
from pathlib import Path
from typing import Unpack

import pytest
import trustme
from test_hislip_encryption import open_client, start_tls
from test_hislip_login import get_mechanisms, log_in
from test_hislip_server import Options
from test_hislip_server import running as running_hislip
from test_scpi_tcp import Options as TcpOptions
from test_scpi_tcp import running as running_tcp

from lxi_host.client_certificates import ClientCertificates
from lxi_host.hislip import HislipServer, Message, MessageType
from lxi_host.scpi import Context, Identity, Instrument, TcpServer

RESULT = MessageType.AUTHENTICATION_RESULT


@pytest.fixture
def instrument() -> Instrument:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))

    @instrument.command("USER?")
    async def user(context: Context) -> str:
        return str(context.user)

    return instrument


@pytest.fixture(autouse=True)
def short_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lxi_host.hislip.server._REFUSAL_DELAY", 0.05)


@pytest.fixture(scope="module")
def client_authority() -> trustme.CA:
    return trustme.CA()


@pytest.fixture
def trusted(client_authority: trustme.CA, tmp_path: Path) -> Path:
    client_authority.cert_pem.write_to_path(tmp_path / "trusted.crt")
    return tmp_path / "trusted.crt"


class Contexts:
    """Creates the contexts of clients, by default without a certificate."""

    def __init__(self, authority: trustme.CA, client_authority: trustme.CA) -> None:
        self.authority = authority
        self.client_authority = client_authority
        self.certificates: dict[str, bytes] = {}

    def __call__(self, name: str | None = None, issuer: trustme.CA | None = None) -> ssl.SSLContext:
        context = ssl.create_default_context()
        self.authority.configure_trust(context)
        if name is not None:
            issuer = issuer or self.client_authority
            certificate = issuer.issue_cert("client.example", common_name=name or None)
            certificate.configure_cert(context)
            pem = certificate.cert_chain_pems[0].bytes().decode()
            self.certificates[name] = ssl.PEM_cert_to_DER_cert(pem)
        return context


@pytest.fixture
def new_context(authority: trustme.CA, client_authority: trustme.CA) -> Contexts:
    return Contexts(authority, client_authority)


async def ask_user(server: TcpServer, context: ssl.SSLContext) -> str:
    """Return the user that a TcpServer sees, or an empty text if it refuses the client."""
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", server.port, ssl=context)
        writer.write(b"USER?\n")
        answer = await reader.readline()
        writer.close()
    except OSError:
        return ""
    return answer.decode().strip()


@pytest.mark.parametrize("require_login", [False, True])
def test_tcp(
    instrument: Instrument,
    files: tuple[Path, Path],
    trusted: Path,
    new_context: Contexts,
    require_login: bool,
) -> None:
    options: TcpOptions = {
        "certificate": files[0],
        "key": files[1],
        "client_certificates": ClientCertificates(trusted),
        "require_login": require_login,
    }
    nobody = "" if require_login else "None"

    async def main() -> None:
        async with running_tcp(instrument, **options) as server:
            assert await ask_user(server, new_context("alice")) == "alice"
            assert await ask_user(server, new_context()) == nobody
            # A certificate without a common name
            assert await ask_user(server, new_context("")) == nobody
            assert await ask_user(server, new_context("alice", trustme.CA())) == ""

    asyncio.run(main())


def test_own_decision_and_reload(
    instrument: Instrument,
    files: tuple[Path, Path],
    trusted: Path,
    new_context: Contexts,
    caplog: pytest.LogCaptureFixture,
) -> None:
    contexts = {name: new_context(name) for name in ("alice", "bob", "error")}

    async def find_user(name: str, certificate: bytes) -> str | None:
        if name == "error":
            raise ValueError("No database")
        return "Alice" if certificate == new_context.certificates["alice"] else None

    certificates = ClientCertificates(trusted, find_user)

    async def main() -> None:
        async with running_tcp(
            instrument, certificate=files[0], key=files[1], client_certificates=certificates
        ) as server:
            assert await ask_user(server, contexts["alice"]) == "Alice"
            assert await ask_user(server, contexts["bob"]) == "None"
            assert "'bob' refused" in caplog.text
            assert await ask_user(server, contexts["error"]) == "None"
            assert "No database" in caplog.text
            # The file can also have a single certificate instead of its authority
            trusted.write_text(ssl.DER_cert_to_PEM_cert(new_context.certificates["bob"]))
            server.reload_certificate()
            assert await ask_user(server, contexts["alice"]) == ""
            assert await ask_user(server, contexts["bob"]) == "None"

    asyncio.run(main())


def test_hislip(
    instrument: Instrument, files: tuple[Path, Path], trusted: Path, new_context: Contexts
) -> None:
    async def find_user(name: str, _: bytes) -> str | None:
        return None if name == "bob" else name

    options: Options = {
        "certificate": files[0],
        "key": files[1],
        "client_certificates": ClientCertificates(trusted, find_user),
    }

    async def main() -> None:
        async with running_hislip(instrument, **options) as server:
            alice, bob, other = [await open_client(server) for _ in range(3)]
            await start_tls(alice, new_context("alice"))
            assert await get_mechanisms(alice) == b"EXTERNAL ANONYMOUS"
            # The certificate alone is no login
            assert await alice.query(b"USER?", True) == b"None\n"
            refusal = await log_in(alice, b"EXTERNAL", b"carol")
            assert refusal == Message(RESULT, 0, payload=b"Users can't act for someone else")
            for identity in b"", b"alice":
                assert await log_in(alice, b"EXTERNAL", identity) == Message(RESULT, 1)
            assert await alice.query(b"USER?", True) == b"alice\n"

            await start_tls(bob, new_context("bob"))
            refusal = await log_in(bob, b"EXTERNAL", b"")
            assert refusal == Message(RESULT, 0, payload=b"The certificate may not log in")
            # Without a certificate, there is nothing to log in with
            await start_tls(other, new_context())
            assert await get_mechanisms(other) == b"ANONYMOUS"

    asyncio.run(main())


@pytest.mark.parametrize("kind", ["TCP", "HiSLIP"])
def test_wrong_options(
    instrument: Instrument,
    files: tuple[Path, Path],
    trusted: Path,
    kind: str,
) -> None:
    def create(**options: Unpack[TcpOptions]) -> TcpServer | HislipServer:
        if kind == "TCP":
            return TcpServer(instrument, **options)
        return HislipServer({"hislip0": instrument}, **options)

    with pytest.raises(ValueError, match="needs encryption"):
        create(client_certificates=ClientCertificates(trusted))
    with pytest.raises(ValueError, match="login needs .*client certificates"):
        create(certificate=files[0], key=files[1], require_login=True)
