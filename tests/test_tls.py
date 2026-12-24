import asyncio
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import trustme
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from lxi_host._tls import create_ssl_context


@pytest.mark.parametrize("has_setting", [True, False])
def test_ciphers(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, has_setting: bool
) -> None:
    """Only what NIST SP 800-52 and BSI TR-02102-2 list, as far as Python can restrict it."""
    calls = []
    if has_setting:
        # Python 3.15 has this
        monkeypatch.setattr(
            ssl.SSLContext, "set_ciphersuites", lambda _, names: calls.append(names), raising=False
        )
    else:
        monkeypatch.setattr(ssl.SSLContext, "set_ciphersuites", None, raising=False)
    context = create_ssl_context(*files)
    names = {c["name"] for c in context.get_ciphers() if c["protocol"] == "TLSv1.2"}
    assert names == {
        f"ECDHE-{key}-AES{size}-GCM-SHA{hash_size}"
        for key in ("ECDSA", "RSA")
        for size, hash_size in ((128, 256), (256, 384))
    }
    assert calls == ["TLS_AES_256_GCM_SHA384:TLS_AES_128_GCM_SHA256"] * has_setting


@pytest.mark.parametrize(
    ("version", "ciphers", "is_accepted"),
    [
        ("TLSv1_3", "DEFAULT", True),
        ("TLSv1_2", "ECDHE+AESGCM", True),
        ("TLSv1_2", "ECDHE+CHACHA20", False),
        ("TLSv1_2", "ECDHE+AES256+SHA384:!AESGCM", False),
    ],
)
def test_handshake(
    authority: trustme.CA, files: tuple[Path, Path], version: str, ciphers: str, is_accepted: bool
) -> None:
    client = ssl.create_default_context()
    authority.configure_trust(client)
    client.maximum_version = ssl.TLSVersion[version]
    client.set_ciphers(ciphers)
    check_connection(files, client, is_accepted)


@pytest.mark.parametrize("version", ["TLSv1_2", "TLSv1_3"])
@pytest.mark.parametrize(("curve", "is_accepted"), [("prime256v1", True), ("X25519", False)])
def test_key_exchange(
    authority: trustme.CA, files: tuple[Path, Path], version: str, curve: str, is_accepted: bool
) -> None:
    """BSI TR-02102-2 does not list X25519."""
    client = ssl.create_default_context()
    authority.configure_trust(client)
    client.maximum_version = ssl.TLSVersion[version]
    client.set_ecdh_curve(curve)
    check_connection(files, client, is_accepted)


def test_renegotiation(files: tuple[Path, Path]) -> None:
    assert create_ssl_context(*files).options & ssl.OP_NO_RENEGOTIATION


@pytest.fixture(scope="module")
def rsa_authority() -> trustme.CA:
    return trustme.CA(key_type=trustme.KeyType.RSA)


def sign_with_pss() -> bytes:
    """trustme can't make such a certificate."""
    key = rsa.generate_private_key(65537, 2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "device")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder(name, name, key.public_key(), 1, now, now + timedelta(days=1))
    ).sign(
        key,
        hashes.SHA256(),
        rsa_padding=padding.PSS(padding.MGF1(hashes.SHA256()), padding.PSS.DIGEST_LENGTH),
    )
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return private + certificate.public_bytes(serialization.Encoding.PEM)


@pytest.mark.parametrize("kind", ["ECDSA", "RSA-PSS", "PKCS #1", "PKCS #1 in the chain"])
def test_signature_of_the_certificate(
    authority: trustme.CA,
    rsa_authority: trustme.CA,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    kind: str,
) -> None:
    """BSI TR-02102-2 recommends PKCS #1 v1.5 only until 2025."""
    path = tmp_path / "device.pem"
    if kind == "RSA-PSS":
        path.write_bytes(sign_with_pss())
    else:
        issuer = rsa_authority if kind == "PKCS #1" else authority
        content = issuer.issue_cert("127.0.0.1").private_key_and_cert_chain_pem.bytes()
        if kind == "PKCS #1 in the chain":
            content += rsa_authority.cert_pem.bytes()
        path.write_bytes(content)
    create_ssl_context(path, path)
    warnings = [record.getMessage() for record in caplog.records]
    assert len(warnings) == kind.startswith("PKCS #1")
    assert all(str(path) in warning and "BSI TR-02102-2" in warning for warning in warnings)


def check_connection(files: tuple[Path, Path], client: ssl.SSLContext, is_accepted: bool) -> None:
    async def main() -> None:
        server = await asyncio.start_server(
            lambda _, writer: writer.close(), "127.0.0.1", 0, ssl=create_ssl_context(*files)
        )
        async with server:
            port = server.sockets[0].getsockname()[1]
            _, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client)
            writer.close()

    if is_accepted:
        asyncio.run(main())
    else:
        with pytest.raises(OSError):
            asyncio.run(main())
