"""Answers the web requests that LXI defines (LXI Device Specification 1.6.2, chapters 9 and 10)."""

import re
from collections.abc import Awaitable, Callable, MutableMapping
from http import HTTPStatus
from importlib import resources
from pathlib import Path
from typing import Any, NamedTuple

from ..identification import SCHEMA_PATH, Identification, read_schema
from .pages import read_logo, welcome_page
from .problem import PROBLEM_SCHEMA_PATH, problem_details

type Scope = MutableMapping[str, Any]
type Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
type Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]

# Older clients look for the schema here (LXI API Extended Function 1.1, chapter 23.10.7)
_OLD_SCHEMA_PATH = SCHEMA_PATH.removeprefix("/lxi/schemas")
_HOST = re.compile(r"[\w.-]+(:\d+)?|\[[0-9A-F:.]+\](:\d+)?", re.ASCII | re.IGNORECASE)
_PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
}


class _Response(NamedTuple):
    status: int
    content_type: str
    body: bytes
    headers: dict[str, str]


class WebApp:
    """An ASGI application with the pages and documents of an LXI device.

    An ASGI server such as uvicorn can run it, and a Django project can pass on the paths / or /lxi
    and those below it. LXI requires HTTPS on port 443, which is up to the server.
    """

    def __init__(self, identify: Callable[[], Identification], *, logo: Path | None = None) -> None:
        """The function is called for each request, so its answer can change at any time.

        LXI requires its logo on the pages. The LXI Consortium licenses it to manufacturers, so it
        is not part of this library.
        """
        self._identify = identify
        self._logo = None if logo is None else read_logo(logo)
        self._routes: dict[str, Callable[[Scope], _Response]] = {
            "/": self._redirect,
            "/lxi": self._welcome,
            "/lxi/": self._welcome,
            "/lxi/identification": self._identification,
            SCHEMA_PATH: self._schema,
            _OLD_SCHEMA_PATH: self._schema,
            PROBLEM_SCHEMA_PATH: self._problem_schema,
        }

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await _run_lifespan(receive, send)
            return
        if scope["type"] != "http":
            raise ValueError(f"The protocol {scope['type']} is not supported")
        response = self._respond(scope)
        headers = {
            "Content-Type": response.content_type,
            "Content-Length": str(len(response.body)),
            "X-Content-Type-Options": "nosniff",
            **response.headers,
        }
        await send(
            {
                "type": "http.response.start",
                "status": response.status,
                "headers": [
                    (name.lower().encode("ascii"), value.encode("latin-1"))
                    for name, value in headers.items()
                ],
            }
        )
        body = b"" if scope["method"] == "HEAD" else response.body
        await send({"type": "http.response.body", "body": body})

    def _respond(self, scope: Scope) -> _Response:
        handler = self._routes.get(scope["path"])
        if handler is None:
            return _problem(404, "There is no such page")
        if scope["method"] not in ("GET", "HEAD"):
            return _problem(405, "Only GET and HEAD are allowed", {"Allow": "GET, HEAD"})
        return handler(scope)

    def _redirect(self, scope: Scope) -> _Response:
        return _Response(307, "text/plain", b"", {"Location": "/lxi"})

    def _welcome(self, scope: Scope) -> _Response:
        page = welcome_page(self._identify(), self._logo)
        return _Response(200, "text/html; charset=utf-8", page.encode(), _PAGE_HEADERS)

    def _identification(self, scope: Scope) -> _Response:
        host = get_host(scope)
        if host is None:
            return _problem(400, "The Host header is missing or not valid")
        document = self._identify().to_xml(f"{scope['scheme']}://{host}")
        return _Response(200, "text/xml", document, {"Cache-Control": "no-store"})

    def _schema(self, scope: Scope) -> _Response:
        return _Response(200, "text/xml", read_schema(), {})

    def _problem_schema(self, scope: Scope) -> _Response:
        schema = resources.files("lxi_host") / "schemas" / "LXIProblemDetails" / "1.0.xsd"
        return _Response(200, "text/xml", schema.read_bytes(), {})


def _problem(status: int, detail: str, headers: dict[str, str] | None = None) -> _Response:
    document = problem_details(HTTPStatus(status).phrase, detail)
    return _Response(status, "application/xml", document, headers or {})


def get_host(scope: Scope) -> str | None:
    """Return the name or address that the client used for this device."""
    hosts = [value.decode("latin-1") for name, value in scope["headers"] if name == b"host"]
    return hosts[0] if len(hosts) == 1 and _HOST.fullmatch(hosts[0]) else None


async def _run_lifespan(receive: Receive, send: Send) -> None:
    """There is nothing to prepare, but the server waits for the answers."""
    while True:
        message = await receive()
        await send({"type": f"{message['type']}.complete"})
        if message["type"] == "lifespan.shutdown":
            return
