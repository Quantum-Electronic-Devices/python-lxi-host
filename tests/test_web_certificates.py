import re
from collections.abc import Sequence
from copy import replace
from pathlib import Path
from typing import Protocol

import pytest
import xmlschema
from test_certificate_store import Authority, Device
from test_web import Answer, Headers, request
from test_web import device as identify
from test_web_api import KEY, LOGIN, Settings

from lxi_host._xml import Document
from lxi_host.certificate_documents import (
    CertificateInfo,
    CertificateList,
    CertificateReference,
    CertificateRequest,
    Literals,
)
from lxi_host.certificate_store import SECURITY_FUNCTION
from lxi_host.configuration import read_schema
from lxi_host.web import WebApp
from lxi_host.web.forms import Message

LIST = "/lxi/api/certificates"
CSR = "/lxi/api/get-csr"
CREATE = "/lxi/api/create-certificate"
REQUEST = CertificateRequest(dns_names=("device.local",))


class Send(Protocol):
    def __call__(
        self,
        path: str,
        method: str = "GET",
        document: Document | bytes = b"",
        headers: Headers = (LOGIN,),
    ) -> Answer: ...


@pytest.fixture
def send(tmp_path: Path) -> Send:
    app = WebApp(identify, settings=Settings(), certificates=Device(tmp_path).store)

    def send(
        path: str,
        method: str = "GET",
        document: Document | bytes = b"",
        headers: Headers = (LOGIN,),
    ) -> Answer:
        body = document if isinstance(document, bytes) else document.to_xml()
        messages: list[Message] = [{"type": "http.request", "body": body}]
        return request(app, path, method, headers=headers, messages=messages)

    return send


def entries(send: Send) -> Sequence[CertificateInfo]:
    status, headers, body = send(LIST)
    assert (status, headers["content-type"]) == (200, "application/xml")
    return CertificateList.from_xml(body).certificates


def test_certificate_of_an_authority(send: Send) -> None:
    status, headers, csr = send(CSR, document=REQUEST)
    assert (status, headers["content-type"]) == (200, "application/pkcs10")
    assert headers["content-transfer-encoding"] == "base64"
    path = f"{LIST}/{entries(send)[1].guid}"
    assert send(path)[1:] == (headers, csr)

    status, headers, body = send(LIST, "POST", Authority().answer(csr))
    assert (status, headers["content-type"]) == (200, "application/xml")
    assert send(path)[0] == 404
    path = f"{LIST}/{CertificateReference.from_xml(body).guid}"
    status, headers, _ = send(path)
    assert (status, headers["content-type"]) == (200, "application/cms")
    assert send(path, "DELETE")[::2] == (200, b"")
    assert [entry.type for entry in entries(send)] == ["IDevID"]


def test_enable_and_disable(send: Send) -> None:
    guids = []
    for _ in range(2):
        status, _, body = send(CREATE, "PUT", REQUEST)
        assert status == 200
        guids.append(CertificateReference.from_xml(body).guid)
    path = f"{LIST}/{guids[1]}/enabled"
    assert Literals.from_xml(send(path)[2]) == Literals(True)
    assert send(path, "PUT", Literals(False))[::2] == (200, b"")
    assert Literals.from_xml(send(path)[2]) == Literals(False)
    status, _, body = send(f"{LIST}/{guids[0]}/enabled", "PUT", Literals(False))
    assert (status, b"at least one certificate" in body) == (400, True)


def test_refused(send: Send) -> None:
    assert send(f"{LIST}/IDevID", "DELETE")[0] == 400
    assert send(LIST, "POST", b"nonsense")[0] == 400
    assert send(LIST, "POST", b" " * ((1 << 20) + 1))[0] == 400
    assert send(CREATE, "PUT", b"nonsense")[0] == 400
    assert send(f"{LIST}/IDevID/enabled", "PUT", b"nonsense")[0] == 400
    assert send(f"{LIST}/other")[0] == 404
    assert send(f"{LIST}/../other")[0] == 404


def test_client_learns_the_algorithms(send: Send) -> None:
    status, _, body = send(CSR, document=CertificateRequest(signature_algorithm=""))
    assert status == 400
    schema = read_served_schema(send, "/lxi/schemas/LXIProblemDetails/1.0")
    schema.validate(body.decode())
    assert re.search(rb"<Title>.*SignatureAlgorithm.*</Title>", body)
    assert b"<Instance>1.2.840.10045.4.3.2,1.2.840.10045.4.3.3<" in body


def test_identification_names_the_algorithms() -> None:
    name, algorithms = SECURITY_FUNCTION.options[0]
    assert name == "CryptoSuites"
    document = replace(identify(), extended_functions=[SECURITY_FUNCTION]).to_xml("http://device")
    assert f"<CryptoSuites>{algorithms}</CryptoSuites>".encode() in document
    assert algorithms == "1.2.840.10045.4.3.2,1.2.840.10045.4.3.3"


def read_served_schema(send: Send, path: str) -> xmlschema.XMLSchema:
    return xmlschema.XMLSchema(send(path, headers=())[2].decode())


@pytest.mark.parametrize(
    ("path", "method", "allowed"),
    [
        (LIST, "PUT", "GET, HEAD, POST"),
        (CSR, "POST", "GET"),
        (CREATE, "GET", "PUT"),
        (f"{LIST}/IDevID", "PUT", "GET, HEAD, DELETE"),
        (f"{LIST}/IDevID/enabled", "DELETE", "GET, HEAD, PUT"),
    ],
)
def test_methods(send: Send, path: str, method: str, allowed: str) -> None:
    status, headers, _ = send(path, method)
    assert (status, headers["allow"]) == (405, allowed)


@pytest.mark.parametrize("path", [LIST, CSR, CREATE, f"{LIST}/IDevID", f"{LIST}/IDevID/enabled"])
def test_password_is_needed(send: Send, path: str) -> None:
    assert send(path, headers=())[0] == 401
    assert send(path, headers=(KEY,))[0] != 401


def test_other_websites_can_not_change_anything(send: Send) -> None:
    headers = (LOGIN, (b"sec-fetch-site", b"cross-site"))
    assert send(LIST, "POST", headers=headers)[0] == 403


@pytest.mark.parametrize(
    "document", [CertificateList, CertificateReference, CertificateRequest, Literals]
)
def test_schemas(
    send: Send,
    document: type[CertificateList | CertificateReference | CertificateRequest | Literals],
) -> None:
    assert send(document.schema_path(), headers=())[2] == read_schema(document)


def test_certificates_need_the_settings(tmp_path: Path) -> None:
    store = Device(tmp_path).store
    with pytest.raises(ValueError, match="need the settings"):
        WebApp(identify, certificates=store)
