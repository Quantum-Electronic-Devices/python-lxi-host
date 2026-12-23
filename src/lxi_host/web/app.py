"""Answers the web requests that LXI defines (LXI Device Specification 1.6.2, chapters 9 and 10)."""

import re
from collections.abc import Awaitable, Callable, MutableMapping
from http import HTTPStatus
from importlib import resources
from pathlib import Path
from typing import Any, NamedTuple

from ..identification import SCHEMA_PATH, Identification, read_schema
from .forms import Receive, Scope, get_header, is_from_own_page, read_form
from .pages import read_logo, welcome_page
from .problem import PROBLEM_SCHEMA_PATH, problem_details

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

    def __init__(
        self,
        identify: Callable[[], Identification],
        *,
        set_indicator: Callable[[bool], Awaitable[None]] | None = None,
        logo: Path | None = None,
    ) -> None:
        """The first function is called for each request, so its answer can change at any time.

        The second one turns the LAN status indicator on or off, for example a blinking light. LXI
        requires it, so that people can find the device that belongs to the page.

        LXI requires its logo on the pages. The LXI Consortium licenses it to manufacturers, so it
        is not part of this library.
        """
        self._identify = identify
        self._set_indicator = set_indicator
        self._is_indicating = False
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
        # What the forms on the pages do
        self._actions: dict[str, Callable[[dict[str, str]], Awaitable[_Response]]] = {}
        if set_indicator is not None:
            self._actions = {"/lxi": self._indicate, "/lxi/": self._indicate}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await _run_lifespan(receive, send)
            return
        if scope["type"] != "http":
            raise ValueError(f"The protocol {scope['type']} is not supported")
        response = await self._respond(scope, receive)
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

    async def _respond(self, scope: Scope, receive: Receive) -> _Response:
        handler = self._routes.get(scope["path"])
        if handler is None:
            return _problem(404, "There is no such page")
        if scope["method"] in ("GET", "HEAD"):
            return handler(scope)
        action = self._actions.get(scope["path"])
        if scope["method"] != "POST" or action is None:
            methods = "GET, HEAD" if action is None else "GET, HEAD, POST"
            return _problem(405, f"The allowed methods are {methods}", {"Allow": methods})
        if not is_from_own_page(scope):
            return _problem(403, "The form comes from another website")
        form = await read_form(receive)
        if form is None:
            return _problem(400, "The form is not valid")
        return await action(form)

    async def _indicate(self, form: dict[str, str]) -> _Response:
        if form.get("indicator") not in ("on", "off"):
            return _problem(400, "The indicator can be on or off")
        assert self._set_indicator is not None
        is_on = form["indicator"] == "on"
        await self._set_indicator(is_on)
        self._is_indicating = is_on
        # The browser loads the page again, and does not repeat the form if the user does that
        return _Response(303, "text/plain", b"", {"Location": "/lxi"})

    def _redirect(self, scope: Scope) -> _Response:
        return _Response(307, "text/plain", b"", {"Location": "/lxi"})

    def _welcome(self, scope: Scope) -> _Response:
        is_indicating = None if self._set_indicator is None else self._is_indicating
        page = welcome_page(self._identify(), self._logo, is_indicating)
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
    host = get_header(scope, b"host")
    return host if host is not None and _HOST.fullmatch(host) else None


async def _run_lifespan(receive: Receive, send: Send) -> None:
    """There is nothing to prepare, but the server waits for the answers."""
    while True:
        message = await receive()
        await send({"type": f"{message['type']}.complete"})
        if message["type"] == "lifespan.shutdown":
            return
