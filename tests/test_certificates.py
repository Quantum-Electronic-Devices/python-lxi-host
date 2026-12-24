import asyncio
import ssl
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from lxi_host.certificates import ensure_certificate


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path]:
    return tmp_path / "device.crt", tmp_path / "device.key"


def create(
    files: tuple[Path, Path],
    common_name: str = "Mäker Model 1 - 42",
    hostnames: Sequence[str] = (),
) -> bool:
    return ensure_certificate(
        *files,
        common_name=common_name,
        manufacturer="Mäker",
        model="Model 1",
        serial_number="42",
        hostnames=hostnames,
    )


def test_content(files: tuple[Path, Path]) -> None:
    assert create(files, hostnames=["device.local"])
    certificate = x509.load_pem_x509_certificate(files[0].read_bytes())
    subject = "serialNumber=42,OU=Model 1,O=Mäker,CN=Mäker Model 1 - 42"
    names = {x509.NameOID.SERIAL_NUMBER: "serialNumber"}
    assert certificate.subject.rfc4514_string(names) == subject
    assert certificate.issuer == certificate.subject
    certificate.verify_directly_issued_by(certificate)
    assert certificate.not_valid_after_utc == datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
    alternatives = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert alternatives.get_values_for_type(x509.DNSName) == ["device.local"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such permissions")
def test_only_the_user_can_read_the_key(files: tuple[Path, Path]) -> None:
    create(files)
    assert files[1].stat().st_mode & 0o777 == 0o600


def test_existing_files_are_kept(files: tuple[Path, Path]) -> None:
    assert create(files)
    before = [file.read_bytes() for file in files]
    assert not create(files, common_name="Other")
    assert [file.read_bytes() for file in files] == before


def test_existing_key_is_used(files: tuple[Path, Path]) -> None:
    create(files)
    key = files[1].read_bytes()
    files[0].unlink()
    assert create(files)
    assert files[1].read_bytes() == key
    ssl.create_default_context(ssl.Purpose.CLIENT_AUTH).load_cert_chain(*files)


def test_key_of_another_kind(files: tuple[Path, Path]) -> None:
    key = rsa.generate_private_key(65537, 2048)
    files[1].write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    with pytest.raises(ValueError, match="not a key for elliptic curves"):
        create(files)


def test_missing_key(files: tuple[Path, Path]) -> None:
    create(files)
    files[1].unlink()
    with pytest.raises(FileNotFoundError, match="is missing"):
        create(files)


def test_failed_write_leaves_nothing_behind(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(source: str, destination: Path) -> None:
        raise OSError("The disk is full")

    monkeypatch.setattr("lxi_host.certificates.os.replace", fail)
    with pytest.raises(OSError, match="full"):
        create(files)
    assert list(files[0].parent.iterdir()) == []


def test_client_that_trusts_the_certificate(files: tuple[Path, Path]) -> None:
    create(files, hostnames=["device.local"])

    async def run() -> None:
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(*files)

        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.write(b"hello")
            writer.close()

        server = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=context)
        async with server:
            port = server.sockets[0].getsockname()[1]
            client = ssl.create_default_context(cafile=files[0])
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", port, ssl=client, server_hostname="device.local"
            )
            assert await reader.read() == b"hello"
            writer.close()
            with pytest.raises(ssl.SSLCertVerificationError):
                await asyncio.open_connection(
                    "127.0.0.1", port, ssl=client, server_hostname="other.local"
                )

    asyncio.run(run())
