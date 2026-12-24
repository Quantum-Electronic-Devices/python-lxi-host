"""The LXI API for certificates (LXI API Extended Function 1.1, 23.10.12 to 23.10.18)."""

import re
from typing import TYPE_CHECKING

from ..certificate_documents import (
    CertificateList,
    CertificateReference,
    CertificateRequest,
    Literals,
)
from ..configuration import DocumentError, read_schema
from .api import DeviceSettings, Handler, protect, serve_schema
from .forms import Receive, Scope, read_body
from .response import Response, problem, refused_document, wrong_method, xml_document

if TYPE_CHECKING:
    from ..certificate_store import CertificateStore

_LIST = "/lxi/api/certificates"
_ITEM = re.compile(rf"{_LIST}/([\w-]+)(/enabled)?", re.ASCII)
_MAX_BODY_SIZE = 1 << 20
_NO_CONTENT = Response(200, "text/plain", b"", {})


class CertificateApi:
    """Lets programs read, request, add and delete the certificates of the device."""

    def __init__(self, store: "CertificateStore", settings: DeviceSettings) -> None:
        self._store = store
        self._handlers: dict[str, Handler] = {
            _LIST: protect(self._respond_list, settings),
            "/lxi/api/get-csr": protect(self._create_request, settings),
            "/lxi/api/create-certificate": protect(self._create_certificate, settings),
        }
        for document in (CertificateList, CertificateReference, CertificateRequest, Literals):
            self._handlers[document.schema_path()] = serve_schema(read_schema(document))
        self._respond_item = protect(self._respond_to_guid, settings)

    def find(self, path: str) -> Handler | None:
        """Return what answers the requests for a path, or None if it is not for this API."""
        return self._respond_item if _ITEM.fullmatch(path) else self._handlers.get(path)

    async def _respond_list(self, scope: Scope, receive: Receive) -> Response:
        if scope["method"] in ("GET", "HEAD"):
            return xml_document(CertificateList(self._store.list()).to_xml())
        if scope["method"] != "POST":
            return wrong_method("GET, HEAD, POST")
        try:
            guid = await self._store.add_certificate(await _read(receive))
        except DocumentError as error:
            return refused_document(error)
        return xml_document(CertificateReference(guid).to_xml())

    async def _create_request(self, scope: Scope, receive: Receive) -> Response:
        # LXI wants a GET with a document, although this is unusual
        if scope["method"] != "GET":
            return wrong_method("GET")
        try:
            request = CertificateRequest.from_xml(await _read(receive))
            return _signing_request(await self._store.create_request(request))
        except DocumentError as error:
            return refused_document(error)

    async def _create_certificate(self, scope: Scope, receive: Receive) -> Response:
        if scope["method"] != "PUT":
            return wrong_method("PUT")
        try:
            request = CertificateRequest.from_xml(await _read(receive))
            guid = await self._store.create_certificate(request)
        except DocumentError as error:
            return refused_document(error)
        return xml_document(CertificateReference(guid).to_xml())

    async def _respond_to_guid(self, scope: Scope, receive: Receive) -> Response:
        match = _ITEM.fullmatch(scope["path"])
        assert match is not None
        guid, is_about_enabled = match.groups()
        entry = self._store.get(guid)
        if entry is None:
            return problem(404, "There is no such certificate")
        try:
            if is_about_enabled:
                return await self._respond_enabled(guid, scope, receive)
            if scope["method"] == "DELETE":
                await self._store.delete(guid)
                return _NO_CONTENT
        except DocumentError as error:
            return refused_document(error)
        if scope["method"] not in ("GET", "HEAD"):
            return wrong_method("GET, HEAD, DELETE")
        kind, content = entry
        if kind == "CSR":
            return _signing_request(content)
        return Response(200, "application/cms", content, {"Cache-Control": "no-store"})

    async def _respond_enabled(self, guid: str, scope: Scope, receive: Receive) -> Response:
        if scope["method"] in ("GET", "HEAD"):
            return xml_document(Literals(self._store.is_enabled(guid)).to_xml())
        if scope["method"] != "PUT":
            return wrong_method("GET, HEAD, PUT")
        wanted = Literals.from_xml(await _read(receive))
        await self._store.set_enabled(guid, bool(wanted.value))
        return _NO_CONTENT


async def _read(receive: Receive) -> bytes:
    body = await read_body(receive, _MAX_BODY_SIZE)
    if body is None:
        raise DocumentError("The document is too long or incomplete")
    return body


def _signing_request(content: bytes) -> Response:
    headers = {"Content-Transfer-Encoding": "base64", "Cache-Control": "no-store"}
    return Response(200, "application/pkcs10", content, headers)
