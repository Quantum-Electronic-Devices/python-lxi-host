import asyncio
import ssl
from copy import replace
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Self, override

import pytest
import trustme
import xmlschema
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, load_pem_private_key, pkcs7

from lxi_host.certificate_documents import (
    CertificateExtension,
    CertificateInfo,
    CertificateList,
    CertificateReference,
    CertificateRequest,
    Literals,
    ObjectValue,
    SubjectName,
    format_time,
)
from lxi_host.certificate_store import CertificateStore
from lxi_host.certificates import ensure_certificate
from lxi_host.configuration import DocumentError, read_schema

SOON = datetime(2040, 1, 2, 3, 4, 5, tzinfo=UTC)
REQUEST = CertificateRequest(dns_names=("device.local",))
ECDSA_SHA384 = "1.2.840.10045.4.3.3"
P384 = "1.2.840.10045.4.3.3"
COMPLETE = CertificateRequest(
    SubjectName(
        "Device",
        "Maker",
        ("Lab", "Room 1"),
        "Town",
        "State",
        "DE",
        "42",
        (ObjectValue("2.5.4.12", "Title"),),
    ),
    ("device.local", "other.local"),
    ("192.0.2.1, 2001:db8::1", "192.0.2.2"),
    SOON,
    P384,
    (CertificateExtension("1.2.3.4", True, value=b"\x05\x00"),),
)


class Device:
    """A store in a directory, and what the program knows of it."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory / "store"
        self.files = directory / "device.crt", directory / "device.key"
        ensure_certificate(
            *self.files,
            common_name="First",
            manufacturer="Maker",
            model="Model 1",
            serial_number="42",
        )
        self.changes = 0
        self.open()

    def open(self) -> None:
        def note_change() -> None:
            self.changes += 1

        self.store = CertificateStore(self.directory, *self.files, on_change=note_change)

    def active(self) -> x509.Certificate:
        """The certificate in use. It must fit to its key."""
        path = self.store.active_file
        ssl.create_default_context(ssl.Purpose.CLIENT_AUTH).load_cert_chain(path)
        return x509.load_pem_x509_certificate(path.read_bytes())

    def names(self) -> list[tuple[str, str]]:
        return [(entry.type, entry.dns_name) for entry in self.store.list()]


@pytest.fixture
def device(tmp_path: Path) -> Device:
    return Device(tmp_path)


class Authority:
    """Signs requests, with an authority in between."""

    def __init__(self) -> None:
        self.root = trustme.CA()
        self.between = self.root.create_child_ca()
        self.certificates = [
            x509.load_pem_x509_certificate(item.cert_pem.bytes())
            for item in [self.between, self.root]
        ]
        key = load_pem_private_key(self.between.private_key_pem.bytes(), None)
        assert isinstance(key, ec.EllipticCurvePrivateKey)
        self.key = key

    def sign(self, pem: bytes, expiration: datetime = SOON) -> x509.Certificate:
        request = x509.load_pem_x509_csr(pem)
        assert request.is_signature_valid
        builder = (
            x509.CertificateBuilder()
            .subject_name(request.subject)
            .issuer_name(self.certificates[0].subject)
            .public_key(request.public_key())
            .serial_number(1)
            .not_valid_before(datetime(2020, 1, 1, tzinfo=UTC))
            .not_valid_after(expiration)
        )
        for extension in request.extensions:
            builder = builder.add_extension(extension.value, extension.critical)
        return builder.sign(self.key, hashes.SHA256())

    def answer(
        self, pem: bytes, encoding: Encoding = Encoding.DER, expiration: datetime = SOON
    ) -> bytes:
        # The order must not matter
        chain = [*reversed(self.certificates), self.sign(pem, expiration)]
        return pkcs7.serialize_certificates(chain, encoding)


@pytest.mark.parametrize(
    "document",
    [
        COMPLETE,
        CertificateRequest(),
        CertificateReference("abc"),
        CertificateList((CertificateInfo("abc", "LDevID", "device.local", True, ""),)),
        Literals(True),
    ],
)
def test_documents(
    document: CertificateList | CertificateReference | CertificateRequest | Literals,
) -> None:
    xml = document.to_xml()
    xmlschema.XMLSchema(read_schema(type(document)).decode()).validate(xml.decode())
    assert type(document).from_xml(xml) == document


def test_wrong_documents() -> None:
    xml = replace(COMPLETE, subject=None).to_xml()
    with pytest.raises(DocumentError, match="ExpirationDateTime: a time such as"):
        CertificateRequest.from_xml(xml.replace(b"20400102030405Z", b"2040-01-02"))
    with pytest.raises(DocumentError, match="value is missing"):
        Literals.from_xml(Literals().to_xml())


def test_first_certificate(device: Device) -> None:
    [entry] = device.store.list()
    assert entry == CertificateInfo("IDevID", "IDevID", "", True, "99991231235959Z")
    first = x509.load_pem_x509_certificate(device.files[0].read_bytes())
    assert device.active() == first
    entry_content = device.store.get("IDevID")
    assert entry_content is not None
    kind, content = entry_content
    assert (kind, pkcs7.load_der_pkcs7_certificates(content)) == ("IDevID", [first])
    assert device.changes == 0


def test_self_signed_certificate(device: Device) -> None:
    guid = asyncio.run(device.store.create_certificate(COMPLETE))
    certificate = device.active()
    assert device.changes == 1
    assert device.store.is_enabled(guid)
    assert certificate.not_valid_after_utc == SOON
    public_key = certificate.public_key()
    assert isinstance(public_key, ec.EllipticCurvePublicKey)
    assert isinstance(public_key.curve, ec.SECP384R1)
    assert certificate.subject.rfc4514_string() == (
        "2.5.4.12=Title,2.5.4.5=42,CN=Device,OU=Room 1,OU=Lab,O=Maker,L=Town,ST=State,C=DE"
    )
    names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert names.get_values_for_type(x509.DNSName) == ["device.local", "other.local"]
    addresses = [str(address) for address in names.get_values_for_type(x509.IPAddress)]
    assert addresses == ["192.0.2.1", "2001:db8::1", "192.0.2.2"]
    extension = certificate.extensions.get_extension_for_oid(x509.ObjectIdentifier("1.2.3.4"))
    assert isinstance(extension.value, x509.UnrecognizedExtension)
    assert (extension.critical, extension.value.value) == (True, b"\x05\x00")


def test_default_values(device: Device) -> None:
    asyncio.run(device.store.create_certificate(CertificateRequest()))
    subject = device.active().subject.rfc4514_string()
    assert subject == "2.5.4.5=42,CN=First,OU=Model 1,O=Maker"
    assert format_time(device.active().not_valid_after_utc) == "99991231235959Z"


@pytest.mark.parametrize("encoding", [Encoding.DER, Encoding.PEM])
def test_certificate_of_an_authority(device: Device, encoding: serialization.Encoding) -> None:
    async def run() -> None:
        authority = Authority()
        request = await device.store.create_request(
            replace(REQUEST, expiration=SOON, signature_algorithm=ECDSA_SHA384)
        )
        assert device.names() == [("IDevID", ""), ("CSR", "device.local")]
        entry = device.store.list()[1]
        assert (entry.is_enabled, entry.expiration) == (True, "20400102030405Z")
        assert device.store.get(entry.guid) == ("CSR", request)
        assert device.changes == 0

        guid = await device.store.add_certificate(authority.answer(request, encoding))
        assert guid != entry.guid
        assert device.changes == 1
        # The request is gone
        assert device.names() == [("IDevID", ""), ("LDevID", "device.local")]
        assert device.store.get(entry.guid) is None
        added = device.store.get(guid)
        assert added is not None
        chain = x509.load_pem_x509_certificates(device.store.active_file.read_bytes())
        assert chain[1:] == authority.certificates
        assert set(pkcs7.load_der_pkcs7_certificates(added[1])) == set(chain)

    asyncio.run(run())


def test_the_newest_certificate_is_used(device: Device) -> None:
    async def run() -> None:
        store = device.store
        first = await store.create_certificate(replace(REQUEST, dns_names=("first",)))
        second = await store.create_certificate(replace(REQUEST, dns_names=("second",)))

        def used() -> str:
            names = device.active().extensions.get_extension_for_class(x509.SubjectAlternativeName)
            return names.value.get_values_for_type(x509.DNSName)[0]

        assert used() == "second"
        await store.set_enabled(second, False)
        assert (used(), device.changes) == ("first", 3)
        assert [entry.is_enabled for entry in store.list()] == [True, True, False]
        for change in (store.set_enabled(first, False), store.delete(first)):
            with pytest.raises(DocumentError, match="at least one certificate"):
                await change
        await store.set_enabled(second, True)
        assert used() == "second"
        await store.delete(first)
        assert (used(), device.changes) == ("second", 4)

        # Everything is still there after a restart
        entries = store.list()
        device.open()
        assert device.store.list() == entries
        await device.store.delete(second)
        assert device.names() == [("IDevID", "")]
        assert device.active() == x509.load_pem_x509_certificate(device.files[0].read_bytes())

    asyncio.run(run())


def test_expired_certificate_is_only_the_last_choice(
    device: Device, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        soon = datetime.now(UTC) + timedelta(days=1)
        await device.store.create_certificate(CertificateRequest())
        await device.store.create_certificate(replace(REQUEST, expiration=soon))

        class Clock(datetime):
            @classmethod
            @override
            def now(cls, tz: tzinfo | None = None) -> Self:
                return cls(2100, 1, 1, tzinfo=tz)

        monkeypatch.setattr("lxi_host.certificate_store.datetime", Clock)
        device.open()
        assert format_time(device.active().not_valid_after_utc) == "99991231235959Z"

    asyncio.run(run())


def test_what_can_not_be_changed(device: Device) -> None:
    async def run() -> None:
        store = device.store
        await store.create_request(REQUEST)
        for guid in ("IDevID", store.list()[1].guid):
            await store.set_enabled(guid, True)
            with pytest.raises(DocumentError, match="can't be turned off"):
                await store.set_enabled(guid, False)
        with pytest.raises(DocumentError, match="can't be deleted"):
            await store.delete("IDevID")
        await store.delete(store.list()[1].guid)
        assert device.names() == [("IDevID", "")]
        assert store.is_enabled("other") is None

    asyncio.run(run())


def test_limits(device: Device, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lxi_host.certificate_store._MAX_REQUESTS", 2)
    monkeypatch.setattr("lxi_host.certificate_store._MAX_CERTIFICATES", 1)

    async def run() -> None:
        for name in ("a", "b", "c"):
            await device.store.create_request(replace(REQUEST, dns_names=(name,)))
        # The oldest one is gone
        assert device.names() == [("IDevID", ""), ("CSR", "b"), ("CSR", "c")]
        await device.store.create_certificate(REQUEST)
        with pytest.raises(DocumentError, match="too many"):
            await device.store.create_certificate(REQUEST)

    asyncio.run(run())


@pytest.mark.parametrize(
    "request_",
    [
        CertificateRequest(SubjectName(country="Germany")),
        CertificateRequest(SubjectName(extra=(ObjectValue("title", "x"),))),
        CertificateRequest(ip_addresses=("192.0.2",)),
        CertificateRequest(dns_names=("dömain",)),
        replace(REQUEST, extensions=(CertificateExtension("2.5.29.17", value=b"\x05\x00"),)),
    ],
)
def test_requests_that_make_no_sense(device: Device, request_: CertificateRequest) -> None:
    for create in (device.store.create_request, device.store.create_certificate):
        with pytest.raises(DocumentError):
            asyncio.run(create(request_))
    assert device.names() == [("IDevID", "")]


def test_expiration_in_the_past(device: Device) -> None:
    past = datetime(2001, 1, 1, tzinfo=UTC)
    with pytest.raises(DocumentError, match="in the past"):
        asyncio.run(device.store.create_certificate(replace(REQUEST, expiration=past)))


def test_unknown_algorithm(device: Device) -> None:
    with pytest.raises(DocumentError) as error:
        asyncio.run(device.store.create_request(CertificateRequest(signature_algorithm="")))
    assert error.value.title is not None and "SignatureAlgorithm" in error.value.title
    assert ECDSA_SHA384 in error.value.accepted


def test_wrong_certificates(device: Device) -> None:
    async def run() -> None:
        authority = Authority()
        request = await device.store.create_request(REQUEST)
        others = pkcs7.serialize_certificates(authority.certificates, Encoding.DER)
        expired = authority.answer(request, expiration=datetime(2021, 1, 1, tzinfo=UTC))
        for data, message in (
            (b"nonsense", "not a certificate"),
            (b"-----BEGIN nonsense", "not a certificate"),
            (others, "does not belong to a request"),
            (expired, "has expired"),
        ):
            with pytest.raises(DocumentError, match=message):
                await device.store.add_certificate(data)
        assert device.names() == [("IDevID", ""), ("CSR", "device.local")]

    asyncio.run(run())


def test_store_without_a_function(device: Device) -> None:
    store = CertificateStore(device.directory, *device.files)
    asyncio.run(store.create_certificate(REQUEST))
    assert len(store.list()) == 2
