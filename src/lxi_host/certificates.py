"""The certificate that a device has from the start (LXI Security 1.1, chapter 22.12.3).

It needs the extra certificates of this package.
"""

import os
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    load_pem_private_key,
)
from cryptography.x509.oid import NameOID

# IEEE 802.1AR wants this date for a certificate that never expires
NEVER = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)


def ensure_certificate(
    certificate: Path,
    key: Path,
    *,
    common_name: str,
    manufacturer: str,
    model: str,
    serial_number: str,
    hostnames: Sequence[str] = (),
) -> bool:
    """Create the two files if they are missing. Return True if there is a new certificate.

    LXI recommends the name for the network discovery as the common name. The certificate never
    expires. As the device signs it itself, clients can only trust it after they have imported it.
    They also need the hostnames in it to match the one they use.

    Only the current user can read the key. On Windows, this depends on the folder.
    """
    if certificate.exists():
        if not key.exists():
            raise FileNotFoundError(f"The key {key} of the certificate {certificate} is missing")
        return False
    private_key = _load_key(key) if key.exists() else _create_key(key)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, manufacturer),
            x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, model),
            x509.NameAttribute(NameOID.SERIAL_NUMBER, serial_number),
        ]
    )
    public_key = private_key.public_key()
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        # The clock of a new device can be wrong
        .not_valid_before(datetime(2020, 1, 1, tzinfo=UTC))
        .not_valid_after(NEVER)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False)
    )
    if hostnames:
        names = [x509.DNSName(hostname) for hostname in hostnames]
        builder = builder.add_extension(x509.SubjectAlternativeName(names), critical=False)
    signed = builder.sign(private_key, hashes.SHA256())
    write_private_file(certificate, signed.public_bytes(Encoding.PEM))
    return True


def _create_key(path: Path) -> ec.EllipticCurvePrivateKey:
    key = ec.generate_private_key(ec.SECP256R1())
    write_private_file(path, key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    return key


def _load_key(path: Path) -> ec.EllipticCurvePrivateKey:
    key = load_pem_private_key(path.read_bytes(), None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ValueError(f"{path} is not a key for elliptic curves")
    return key


def write_private_file(path: Path, data: bytes) -> None:
    """Write a file that is complete or not there at all. Only the current user can read it."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(descriptor)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
