import asyncio
import base64
import hashlib
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from scramp import ScramClient
from scramp.core import CBindData
from test_hislip_encryption import expect_fatal_error, open_client, start_tls
from test_hislip_login import get_mechanisms, log_in
from test_hislip_server import Client, Options, running

from lxi_host._tls import end_point_binding
from lxi_host.hislip import Message, MessageType, ScramKeys
from lxi_host.hislip.login import LoginError, Success
from lxi_host.hislip.scram import Scram, prepare
from lxi_host.scpi import Context, Identity, Instrument

PLAIN, PLUS = "SCRAM-SHA-256", "SCRAM-SHA-256-PLUS"
END_POINT, UNIQUE = "tls-server-end-point", "tls-unique"
# From the LXI API Extended Function, for the password 123456
LXI_EXAMPLE = (
    "SCRAM-SHA-256$4096:sY29SmrcV71GPelgD3H1dg==$NicztZlfZMbAFFbqamvsz8tCZlTc5h2a9zNpteOxsrc="
    ":93tB38XwNA5sE7xni/SyGVL8biMIB+ftW050VwR5/lc="
)
KEYS = {
    "Jürgen": ScramKeys.from_password("säcret", 4096),
    "a,b=c": ScramKeys.from_password("password", 5000),
}


async def find_keys(user: str) -> ScramKeys | None:
    if user == "error":
        raise ValueError("No database")
    return KEYS.get(user)


@pytest.fixture
def instrument() -> Instrument:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))

    @instrument.command("USER?")
    async def user(context: Context) -> str:
        return str(context.user).encode("unicode-escape").decode()

    return instrument


@pytest.fixture(autouse=True)
def short_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lxi_host.hislip.server._REFUSAL_DELAY", 0)


@pytest.fixture
def options(files: tuple[Path, Path]) -> Options:
    return {"certificate": files[0], "key": files[1], "find_scram_keys": find_keys}


async def log_in_with_scram(
    client: Client, mechanism: str, user: str, password: str, binding: str | None = None
) -> Message:
    """Log in like a real client, which also checks the server."""
    channel_binding = None if binding is None else (binding, client.sync.get_tls().tls)
    scram = ScramClient([mechanism], user, password, channel_binding=channel_binding)
    question = await log_in(client, mechanism.encode(), scram.get_client_first().encode())
    assert question.type is MessageType.AUTHENTICATION_EXCHANGE
    scram.set_server_first(question.payload.decode())
    result = await client.sync.ask(
        MessageType.AUTHENTICATION_EXCHANGE, payload=scram.get_client_final().encode()
    )
    assert result.type is MessageType.AUTHENTICATION_RESULT
    if result.control_code == 1:
        scram.set_server_final(result.payload.decode())
    return result


@pytest.mark.parametrize(
    ("mechanism", "binding", "version"),
    [
        (PLAIN, None, ssl.TLSVersion.TLSv1_3),
        (PLUS, END_POINT, ssl.TLSVersion.TLSv1_2),
        (PLUS, END_POINT, ssl.TLSVersion.TLSv1_3),
        (PLUS, UNIQUE, ssl.TLSVersion.TLSv1_2),
    ],
)
def test_login(
    instrument: Instrument,
    options: Options,
    context: ssl.SSLContext,
    mechanism: str,
    binding: str | None,
    version: ssl.TLSVersion,
) -> None:
    context.minimum_version = context.maximum_version = version

    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            await start_tls(client, context)
            assert await get_mechanisms(client) == b"SCRAM-SHA-256-PLUS SCRAM-SHA-256 ANONYMOUS"
            for user, password in ("Jürgen", "säcret"), ("a,b=c", "password"):
                result = await log_in_with_scram(client, mechanism, user, password, binding)
                assert result.control_code == 1
                name = user.encode("unicode-escape") + b"\n"
                assert await client.query(b"USER?", True) == name

    asyncio.run(main())


@pytest.mark.parametrize(
    ("user", "password"), [("Jürgen", "wrong"), ("nobody", "säcret"), ("nobody", "x")]
)
def test_wrong_password_or_user(
    instrument: Instrument, options: Options, context: ssl.SSLContext, user: str, password: str
) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            await start_tls(client, context)
            result = await log_in_with_scram(client, PLUS, user, password, END_POINT)
            text = b"Wrong user name or password"
            assert result == Message(MessageType.AUTHENTICATION_RESULT, 0, payload=text)
            assert await client.query(b"USER?") == b"None\n"

    asyncio.run(main())


def test_someone_between_the_connections(
    instrument: Instrument, options: Options, context: ssl.SSLContext
) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            client, other = await open_client(server), await open_client(server)
            context.maximum_version = ssl.TLSVersion.TLSv1_2
            await start_tls(client, context)
            await start_tls(other, context)
            # The user has a TLS connection to someone else, who passes the login on
            scram = ScramClient(
                [PLUS], "Jürgen", "säcret", channel_binding=(UNIQUE, other.sync.get_tls().tls)
            )
            question = await log_in(client, PLUS.encode(), scram.get_client_first().encode())
            scram.set_server_first(question.payload.decode())
            result = await client.sync.ask(
                MessageType.AUTHENTICATION_EXCHANGE, payload=scram.get_client_final().encode()
            )
            assert (result.control_code, result.payload) == (
                0,
                b"The channel bindings do not match",
            )

    asyncio.run(main())


@pytest.mark.parametrize(
    ("mechanism", "message", "text"),
    [
        (PLAIN, "y,,n=x,r=1", b"The server does support channel binding"),
        (PLUS, "p=tls-unique,,n=x,r=1", b"This channel binding is not supported"),
        (PLAIN, "n,a=admin,n=x,r=1", b"Users can't act for someone else"),
        # The same name is allowed, so this one gets one step further
        (PLAIN, "n,a=error,n=error,r=1", b"The password could not be checked"),
    ],
)
def test_refused_first_message(
    instrument: Instrument,
    options: Options,
    context: ssl.SSLContext,
    mechanism: str,
    message: str,
    text: bytes,
) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            # tls-unique does not exist with TLS 1.3
            context.minimum_version = ssl.TLSVersion.TLSv1_3
            await start_tls(client, context)
            result = await log_in(client, mechanism.encode(), message.encode())
            assert result == Message(MessageType.AUTHENTICATION_RESULT, 0, payload=text)

    asyncio.run(main())


@pytest.mark.parametrize(
    ("mechanism", "message"),
    [
        (PLAIN, "p=tls-server-end-point,,n=x,r=1"),
        (PLUS, "n,,n=x,r=1"),
        (PLAIN, "n,,n=,r=1"),
        (PLAIN, "n,,n=x"),
        (PLAIN, "n,,n=x=2D,r=1"),
        (PLAIN, "n,,m=x,n=x,r=1"),
        (PLAIN, f"n,,n={'x' * 256},r=1"),
    ],
)
def test_malformed_first_message(
    instrument: Instrument, options: Options, context: ssl.SSLContext, mechanism: str, message: str
) -> None:
    async def main() -> None:
        async with running(instrument, **options) as server:
            client = await open_client(server)
            await start_tls(client, context)
            client.sync.send(MessageType.AUTHENTICATION_START, payload=mechanism.encode())
            client.sync.send(MessageType.AUTHENTICATION_EXCHANGE, payload=message.encode())
            await expect_fatal_error(client)

    asyncio.run(main())


@pytest.mark.parametrize(
    ("message", "error"),
    [
        ("c=biws,r={nonce},p=AAAA", LoginError),
        ("c=biws,r={nonce},p=A", ValueError),
        ("c=biws,r={nonce}x,p=AAAA", ValueError),
        ("c=biws,r={nonce}", ValueError),
        ("c=eSws,r={nonce},p=AAAA", LoginError),
    ],
)
def test_wrong_final_message(message: str, error: type[ValueError]) -> None:
    async def main() -> None:
        scram = Scram(find_keys, {}, is_plus=False)
        question = await scram.answer("n,,n=Jürgen,r=abc".encode())
        assert isinstance(question, bytes)
        nonce = question.decode().split(",")[0].removeprefix("r=")
        assert nonce.startswith("abc") and len(nonce) > 20
        with pytest.raises(error):
            await scram.answer(message.format(nonce=nonce).encode())

    asyncio.run(main())


def test_example_of_the_standard(monkeypatch: pytest.MonkeyPatch) -> None:
    # RFC 7677, chapter 3
    salt = base64.b64decode("W22ZaJ0SNY7soEsUEjb6gQ==")
    salted = hashlib.pbkdf2_hmac("sha256", b"pencil", salt, 4096)
    keys = ScramKeys.from_salted_password(salted, salt, 4096)
    monkeypatch.setattr(
        "lxi_host.hislip.scram.secrets.token_urlsafe", lambda _: "%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0"
    )

    async def find(user: str) -> ScramKeys:
        return keys

    async def main() -> None:
        scram = Scram(find, {}, is_plus=False)
        question = await scram.answer(b"n,,n=user,r=rOprNGfwEbeRWgbNEkqO")
        assert question == (
            b"r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,"
            b"s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096"
        )
        result = await scram.answer(
            b"c=biws,r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,"
            b"p=dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ="
        )
        assert result == Success("user", b"v=6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4=")

    asyncio.run(main())


def test_keys_as_text() -> None:
    keys = ScramKeys.from_text(LXI_EXAMPLE)
    assert str(keys) == LXI_EXAMPLE
    salted = hashlib.pbkdf2_hmac("sha256", b"123456", keys.salt, 4096)
    assert ScramKeys.from_salted_password(salted, keys.salt, 4096) == keys
    # The keys must not end in a log by accident
    assert "stored_key" not in repr(keys)
    for text in "", LXI_EXAMPLE.replace("256", "1"), LXI_EXAMPLE.replace("sY", "s"):
        with pytest.raises(ValueError):
            ScramKeys.from_text(text)


@pytest.mark.parametrize(
    ("text", "prepared"),
    [
        # RFC 4013, chapter 3
        ("I\u00adX", "IX"),
        ("user", "user"),
        ("USER", "USER"),
        ("\u00aa", "a"),
        ("\u2168", "IX"),
        ("a\u00a0b", "a b"),
        ("\u06271\u0628", "\u06271\u0628"),
    ],
)
def test_prepared_text(text: str, prepared: str) -> None:
    assert prepare(text) == prepared


@pytest.mark.parametrize("text", ["", "\u00ad", "\x07", "\u06271", "\u0627a\u0628", "\u0221"])
def test_text_that_is_not_allowed(text: str) -> None:
    with pytest.raises(ValueError):
        prepare(text)


@pytest.mark.parametrize("algorithm", [hashes.SHA256(), hashes.SHA384(), hashes.SHA512()])
@pytest.mark.parametrize("kind", ["rsa", "ecdsa"])
def test_end_point_binding(
    tmp_path: Path, kind: str, algorithm: hashes.SHA256 | hashes.SHA384 | hashes.SHA512
) -> None:
    key: rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey
    if kind == "rsa":
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    else:
        key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "device")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder(name, name, key.public_key(), 1, now, now + timedelta(1))
    ).sign(key, algorithm)
    file = tmp_path / "device.crt"
    encoding = serialization.Encoding
    file.write_bytes(b"A comment\n" + certificate.public_bytes(encoding.PEM))
    expected = CBindData.from_der(certificate.public_bytes(encoding.DER))
    assert end_point_binding(file) == bytes(expected)
