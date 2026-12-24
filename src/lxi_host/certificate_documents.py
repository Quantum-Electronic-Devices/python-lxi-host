"""The documents of the LXI API for certificates (LXI API Extended Function 1.1, 23.14 to 23.16)."""

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import override

from ._xml import (
    BASE64,
    BOOLEAN,
    STRING,
    Document,
    DocumentError,
    Element,
    Kind,
    attribute,
    child,
    children,
    text,
)

_TIME = re.compile("[0-9]{14}Z")


def parse_time(content: str) -> datetime:
    """Read an ASN.1 GeneralizedTime such as 20301231235959Z."""
    if not _TIME.fullmatch(content.strip()):
        raise ValueError("a time such as 20301231235959Z is expected")
    return datetime.strptime(content.strip(), "%Y%m%d%H%M%SZ").replace(tzinfo=UTC)


def format_time(time: datetime) -> str:
    time = time.astimezone(UTC)
    # strftime writes years before 1000 in different ways, but no certificate is that old
    return time.strftime("%Y%m%d%H%M%SZ")


_GENERALIZED_TIME = Kind(parse_time, format_time)


class ObjectValue(Element):
    """A part of the name that LXI has no element for."""

    object_id: str = text("ObjectID", STRING)
    value: str = text("ObjectValue", STRING)


class SubjectName(Element):
    """The name of the device in a certificate. What is missing is taken from its first one."""

    common_name: str | None = text("CommonName", STRING, default=None)
    organization: str | None = text("Organization", STRING, default=None)
    organizational_units: Sequence[str] = children("OrganizationalUnit", default=())
    locality: str | None = text("Locality", STRING, default=None)
    state: str | None = text("State", STRING, default=None)
    country: str | None = text("Country", STRING, default=None)
    serial_number: str | None = text("SerialNumber", STRING, default=None)
    extra: Sequence[ObjectValue] = children("ExtraSubjectAttribute", ObjectValue, default=())


class CertificateExtension(Element):
    object_id: str = text("ObjectID", STRING)
    critical: bool = text("Critical", BOOLEAN, default=False)
    value: bytes = text("ObjectValue", BASE64, kw_only=True)


class CertificateRequest(Document):
    """What a client wants to have in a certificate."""

    root_name = "LXICertificateRequest"

    subject: SubjectName | None = child("SubjectName", SubjectName, default=None)
    dns_names: Sequence[str] = children("AltDnsName", default=())
    ip_addresses: Sequence[str] = children("AltIPAddress", default=())
    """Each can have several addresses, separated by commas."""
    expiration: datetime | None = text("ExpirationDateTime", _GENERALIZED_TIME, default=None)
    signature_algorithm: str | None = text("SignatureAlgorithm", STRING, default=None)
    """An object identifier such as 1.2.840.10045.4.3.2."""
    extensions: Sequence[CertificateExtension] = children(
        "CertificateExtension", CertificateExtension, default=()
    )


class CertificateInfo(Element):
    guid: str = attribute("GUID", STRING)
    type: str = attribute("Type", STRING)
    """IDevID for the first one, LDevID for one that a user has added, and CSR for a request."""
    dns_name: str = attribute("DNSName", STRING)
    is_enabled: bool = attribute("Enabled", BOOLEAN)
    expiration: str = attribute("expirationDateTime", STRING)
    """An ASN.1 GeneralizedTime, or empty for a request without one."""


class CertificateList(Document):
    root_name = "LXICertificateList"

    certificates: Sequence[CertificateInfo] = children(
        "CertificateInfo", CertificateInfo, default=()
    )


class CertificateReference(Document):
    root_name = "LXICertificateRef"

    guid: str = attribute("GUID", STRING)


class Literals(Document):
    """A single value."""

    root_name = "LXILiterals"
    has_extensions = True

    value: bool | None = attribute("value", BOOLEAN, default=None)

    @override
    def check(self) -> None:
        if self.value is None:
            raise DocumentError("The attribute value is missing")
