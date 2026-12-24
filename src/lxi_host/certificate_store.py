"""Keeps the certificates that users add to a device (LXI Security 1.1, chapter 22.12).

It needs the extra certificates of this package.
"""

import asyncio
import ipaddress
import json
import uuid
from collections.abc import Callable, Iterable
from copy import replace
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    pkcs7,
)
from cryptography.x509.oid import NameOID

from .certificate_documents import (
    CertificateInfo,
    CertificateRequest,
    SubjectName,
    format_time,
)
from .certificates import NEVER, write_private_file
from .configuration import DocumentError
from .identification import ExtendedFunction

type _Hash = hashes.SHA256 | hashes.SHA384

_DEVICE_GUID = "IDevID"
_REQUEST = "CSR"
_CERTIFICATE = "LDevID"
# More could fill the disk
_MAX_REQUESTS = 20
_MAX_CERTIFICATES = 20

_ALGORITHMS: dict[str, tuple[type[ec.EllipticCurve], _Hash]] = {
    # ECDSA with SHA-256 or SHA-384. RSA with PKCS #1 v1.5 is no longer recommended by the BSI
    "1.2.840.10045.4.3.2": (ec.SECP256R1, hashes.SHA256()),
    "1.2.840.10045.4.3.3": (ec.SECP384R1, hashes.SHA384()),
}
_DEFAULT_ALGORITHM = "1.2.840.10045.4.3.2"
SECURITY_FUNCTION = ExtendedFunction(
    "LXI Security", "1.1", [("CryptoSuites", ",".join(_ALGORITHMS))]
)
"""What the identification document says about LXI Security. The suites are the signature algorithms
that clients can choose for a new certificate."""


@dataclass(frozen=True)
class _Entry:
    """A file of the store."""

    guid: str
    type: str
    number: int
    """The order in which they were added."""
    content: str
    """The certificate and those of its authorities, or the request, in PEM format."""
    key: str
    is_enabled: bool = True
    expiration: str = ""
    """What the client wants for a request."""

    def certificates(self) -> list[x509.Certificate]:
        return x509.load_pem_x509_certificates(self.content.encode())


class CertificateStore:
    """The certificates of a device, and the requests for new ones.

    The device uses the newest certificate that a user has added, and its first one only if there is
    none. The file active_file has this certificate and its key, for example for WebServer.
    """

    def __init__(
        self,
        directory: Path,
        device_certificate: Path,
        device_key: Path,
        *,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        """The two files are the first certificate of the device, such as from ensure_certificate.

        The directory belongs to the store, and is created if it is missing. The function is called
        when active_file has changed, so that the servers can use it.
        """
        self._directory = directory
        self._on_change = on_change
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._device = _Entry(
            _DEVICE_GUID, _DEVICE_GUID, 0, device_certificate.read_text(), device_key.read_text()
        )
        self._entries = {
            entry.guid: entry
            for entry in (
                _Entry(**json.loads(path.read_text())) for path in directory.glob("*.json")
            )
        }
        # Changes run one after the other
        self._lock = asyncio.Lock()
        self._write_active()

    @property
    def active_file(self) -> Path:
        return self._directory / "active.pem"

    def list(self) -> tuple[CertificateInfo, ...]:
        entries = sorted(self._entries.values(), key=lambda entry: entry.number)
        return tuple(_describe(entry) for entry in [self._device, *entries])

    def get(self, guid: str) -> tuple[str, bytes] | None:
        """Return the type of an entry and its content, or None if there is no such entry.

        A request is in PEM format, and a certificate with those of its authorities in CMS format.
        """
        entry = self._find(guid)
        if entry is None:
            return None
        if entry.type == _REQUEST:
            return entry.type, entry.content.encode()
        return entry.type, pkcs7.serialize_certificates(entry.certificates(), Encoding.DER)

    def is_enabled(self, guid: str) -> bool | None:
        """Return None if there is no such entry."""
        entry = self._find(guid)
        return None if entry is None else entry.is_enabled

    async def set_enabled(self, guid: str, is_enabled: bool) -> None:
        """Raise a DocumentError if this is not possible."""
        async with self._lock:
            entry = self._entries.get(guid)
            if entry is None or entry.type == _REQUEST:
                if not is_enabled:
                    raise DocumentError("This can't be turned off")
                return
            others = [other for other in self._get_enabled() if other is not entry]
            if not is_enabled and not others:
                raise DocumentError("The device needs at least one certificate that is enabled")
            self._save(replace(entry, is_enabled=is_enabled))
            self._update()

    async def delete(self, guid: str) -> None:
        """Raise a DocumentError if this is not possible."""
        async with self._lock:
            if guid not in self._entries:
                raise DocumentError("The first certificate of the device can't be deleted")
            entry = self._entries[guid]
            rest = [other for other in self._entries.values() if other.type == _CERTIFICATE]
            others = [other for other in self._get_enabled() if other is not entry]
            if entry.type == _CERTIFICATE and rest != [entry] and not others:
                raise DocumentError("The device needs at least one certificate that is enabled")
            self._delete(guid)
            self._update()

    async def create_request(self, request: CertificateRequest) -> bytes:
        """Create a key, and return the request for a certificate in PEM format."""
        key, algorithm = _create_key(request)
        builder = x509.CertificateSigningRequestBuilder()
        try:
            builder = builder.subject_name(self._create_name(request.subject))
            for extension, critical in _create_extensions(request):
                builder = builder.add_extension(extension, critical)
            content = builder.sign(key, algorithm).public_bytes(Encoding.PEM)
        except ValueError as error:
            raise DocumentError(str(error)) from None
        async with self._lock:
            requests = [entry for entry in self._entries.values() if entry.type == _REQUEST]
            if len(requests) >= _MAX_REQUESTS:
                self._delete(min(requests, key=lambda entry: entry.number).guid)
            expiration = "" if request.expiration is None else format_time(request.expiration)
            self._add(_REQUEST, content, _write_key(key), expiration)
        return content

    async def create_certificate(self, request: CertificateRequest) -> str:
        """Create a certificate that the device signs itself, and use it. Return its GUID.

        It never expires if the client does not say when.
        """
        key, algorithm = _create_key(request)
        now = datetime.now(UTC)
        expiration = request.expiration or NEVER
        if expiration <= now:
            raise DocumentError("The expiration date is in the past")
        public_key = key.public_key()
        try:
            name = self._create_name(request.subject)
            builder = (
                x509.CertificateBuilder()
                .subject_name(name)
                .issuer_name(name)
                .public_key(public_key)
                .serial_number(x509.random_serial_number())
                .not_valid_before(now)
                .not_valid_after(expiration)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(
                    x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False
                )
            )
            for extension, critical in _create_extensions(request):
                builder = builder.add_extension(extension, critical)
            content = builder.sign(key, algorithm).public_bytes(Encoding.PEM)
        except ValueError as error:
            raise DocumentError(str(error)) from None
        async with self._lock:
            self._check_space()
            guid = self._add(_CERTIFICATE, content, _write_key(key))
            self._update()
        return guid

    async def add_certificate(self, data: bytes) -> str:
        """Use a certificate for one of the requests, and return its GUID.

        The data has the CMS format, and can include the certificates of the authorities.
        """
        try:
            if data.lstrip().startswith(b"-----BEGIN"):
                certificates = pkcs7.load_pem_pkcs7_certificates(data)
            else:
                certificates = pkcs7.load_der_pkcs7_certificates(data)
        except ValueError:
            raise DocumentError("This is not a certificate in the CMS format") from None
        async with self._lock:
            certificate, request = self._match(certificates)
            if certificate.not_valid_after_utc <= datetime.now(UTC):
                raise DocumentError("The certificate has expired")
            self._check_space()
            chain = _sort_chain(certificate, certificates)
            content = b"".join(item.public_bytes(Encoding.PEM) for item in chain)
            guid = self._add(_CERTIFICATE, content, request.key)
            self._delete(request.guid)
            self._update()
        return guid

    def _match(self, certificates: Iterable[x509.Certificate]) -> tuple[x509.Certificate, _Entry]:
        """Find the certificate for the device, and the request that it belongs to."""
        requests = {
            _get_public_bytes(x509.load_pem_x509_csr(entry.content.encode())): entry
            for entry in self._entries.values()
            if entry.type == _REQUEST
        }
        for certificate in certificates:
            request = requests.get(_get_public_bytes(certificate))
            if request is not None:
                return certificate, request
        raise DocumentError("The certificate does not belong to a request of this device")

    def _create_name(self, wanted: SubjectName | None) -> x509.Name:
        wanted = wanted or SubjectName()
        first = self._device.certificates()[0].subject
        name: list[x509.NameAttribute[Any]] = []
        for oid, values in (
            (NameOID.COUNTRY_NAME, [wanted.country]),
            (NameOID.STATE_OR_PROVINCE_NAME, [wanted.state]),
            (NameOID.LOCALITY_NAME, [wanted.locality]),
            (NameOID.ORGANIZATION_NAME, [wanted.organization]),
            (NameOID.ORGANIZATIONAL_UNIT_NAME, wanted.organizational_units),
            (NameOID.COMMON_NAME, [wanted.common_name]),
            (NameOID.SERIAL_NUMBER, [wanted.serial_number]),
        ):
            given = [value for value in values if value is not None]
            if given:
                name += [x509.NameAttribute(oid, value) for value in given]
            else:
                name += first.get_attributes_for_oid(oid)
        for item in wanted.extra:
            name.append(x509.NameAttribute(x509.ObjectIdentifier(item.object_id), item.value))
        return x509.Name(name)

    def _find(self, guid: str) -> _Entry | None:
        return self._device if guid == _DEVICE_GUID else self._entries.get(guid)

    def _check_space(self) -> None:
        count = sum(entry.type == _CERTIFICATE for entry in self._entries.values())
        if count >= _MAX_CERTIFICATES:
            raise DocumentError("There are too many certificates, so delete one first")

    def _add(self, kind: str, content: bytes, key: str, expiration: str = "") -> str:
        number = max((entry.number for entry in self._entries.values()), default=0) + 1
        guid = str(uuid.uuid4())
        self._save(_Entry(guid, kind, number, content.decode(), key, expiration=expiration))
        return guid

    def _save(self, entry: _Entry) -> None:
        content: dict[str, Any] = vars(entry)
        write_private_file(self._directory / f"{entry.guid}.json", json.dumps(content).encode())
        self._entries[entry.guid] = entry

    def _delete(self, guid: str) -> None:
        (self._directory / f"{guid}.json").unlink()
        del self._entries[guid]

    def _get_enabled(self) -> Iterable[_Entry]:
        return [
            entry
            for entry in self._entries.values()
            if entry.type == _CERTIFICATE and entry.is_enabled
        ]

    def _write_active(self) -> bool:
        """Return True if the device has to use another certificate."""
        now = datetime.now(UTC)
        entry = max(
            self._get_enabled(),
            # One that has expired is still better than the first one, which LXI does not allow then
            key=lambda entry: (entry.certificates()[0].not_valid_after_utc > now, entry.number),
            default=self._device,
        )
        content = f"{entry.content.strip()}\n{entry.key}".encode()
        if self.active_file.exists() and self.active_file.read_bytes() == content:
            return False
        write_private_file(self.active_file, content)
        return True

    def _update(self) -> None:
        if self._write_active() and self._on_change is not None:
            self._on_change()


def _describe(entry: _Entry) -> CertificateInfo:
    content: x509.Certificate | x509.CertificateSigningRequest
    if entry.type == _REQUEST:
        content = x509.load_pem_x509_csr(entry.content.encode())
        expiration = entry.expiration
    else:
        content = entry.certificates()[0]
        expiration = format_time(content.not_valid_after_utc)
    try:
        extension = content.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        names = extension.value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        names = []
    return CertificateInfo(
        entry.guid, entry.type, names[0] if names else "", entry.is_enabled, expiration
    )


def _create_key(request: CertificateRequest) -> tuple[ec.EllipticCurvePrivateKey, _Hash]:
    wanted = request.signature_algorithm
    algorithm = _ALGORITHMS.get(_DEFAULT_ALGORITHM if wanted is None else wanted.strip())
    if algorithm is None:
        error = DocumentError("The device does not support this SignatureAlgorithm")
        error.title = "The SignatureAlgorithm is invalid"
        error.accepted = tuple(_ALGORITHMS)
        raise error
    curve, hash_algorithm = algorithm
    return ec.generate_private_key(curve()), hash_algorithm


def _write_key(key: ec.EllipticCurvePrivateKey) -> str:
    return key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode()


def _create_extensions(request: CertificateRequest) -> list[tuple[x509.ExtensionType, bool]]:
    extensions: list[tuple[x509.ExtensionType, bool]] = []
    addresses = ",".join(request.ip_addresses).split(",")
    names: list[x509.GeneralName] = [x509.DNSName(name) for name in request.dns_names]
    names += [x509.IPAddress(ipaddress.ip_address(item.strip())) for item in addresses if item]
    if names:
        extensions.append((x509.SubjectAlternativeName(names), False))
    for item in request.extensions:
        extension = x509.UnrecognizedExtension(x509.ObjectIdentifier(item.object_id), item.value)
        extensions.append((extension, item.critical))
    return extensions


def _get_public_bytes(item: x509.Certificate | x509.CertificateSigningRequest) -> bytes:
    return item.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)


def _sort_chain(
    certificate: x509.Certificate, certificates: Iterable[x509.Certificate]
) -> list[x509.Certificate]:
    """Return the certificate, then the one of its authority, and so on."""
    rest = [item for item in certificates if item != certificate]
    chain = [certificate]
    while True:
        issuers = [item for item in rest if item.subject == chain[-1].issuer]
        if not issuers:
            return chain
        chain.append(issuers[0])
        rest.remove(issuers[0])
