"""Answers the web requests that LXI defines (LXI Device Specification 1.6.2, chapters 9 and 10)."""

import asyncio
import base64
import re
from collections.abc import Awaitable, Callable, MutableMapping
from http import HTTPStatus
from importlib import resources
from pathlib import Path
from typing import Any, NamedTuple

from ..identification import SCHEMA_PATH, Identification, read_schema
from .forms import Receive, Scope, get_header, is_from_own_page, read_form
from .network import NETWORK_PATH, NetworkConfiguration, network_form, parse_settings
from .pages import page, read_logo, welcome_page
from .problem import PROBLEM_SCHEMA_PATH, problem_details

type Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]

# Older clients look for the schema here (LXI API Extended Function 1.1, chapter 23.10.7)
_OLD_SCHEMA_PATH = SCHEMA_PATH.removeprefix("/lxi/schemas")
_HOST = re.compile(r"[\w.-]+(:\d+)?|\[[0-9A-F:.]+\](:\d+)?", re.ASCII | re.IGNORECASE)
# Slows down those who try many passwords
_REFUSAL_DELAY = 1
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
        get_indicator: Callable[[], Awaitable[bool]] | None = None,
        network: NetworkConfiguration | None = None,
        check_password: Callable[[str, str], Awaitable[bool]] | None = None,
        logo: Path | None = None,
    ) -> None:
        """The first function is called for each request, so its answer can change at any time.

        The second one turns the LAN status indicator on or off, for example a blinking light. LXI
        requires it, so that people can find the device that belongs to the page.
        The third one returns whether it is on. Without it, the page shows what was last chosen
        there, which is wrong if something else also turns the indicator on or off.

        LXI also requires a page for the network settings, protected with a password. The password
        check gets the user name and the password, and returns True if they are right.

        LXI requires its logo on the pages. The LXI Consortium licenses it to manufacturers, so it
        is not part of this library.
        """
        if get_indicator is not None and set_indicator is None:
            raise ValueError("Without a way to set the indicator, the page doesn't show it")
        if network is not None and check_password is None:
            raise ValueError("The network settings need a password check")
        self._identify = identify
        self._network = network
        self._check_password = check_password
        self._set_indicator = set_indicator
        self._get_indicator = get_indicator
        self._is_indicating = False
        self._logo = None if logo is None else read_logo(logo)
        self._routes: dict[str, Callable[[Scope], Awaitable[_Response]]] = {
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
        if scope["path"] == NETWORK_PATH and self._network is not None:
            return await self._configure_network(self._network, scope, receive)
        handler = self._routes.get(scope["path"])
        if handler is None:
            return _problem(404, "There is no such page")
        if scope["method"] in ("GET", "HEAD"):
            return await handler(scope)
        action = self._actions.get(scope["path"])
        if scope["method"] != "POST" or action is None:
            return _wrong_method("GET, HEAD" if action is None else "GET, HEAD, POST")
        if not is_from_own_page(scope):
            return _problem(403, "The form comes from another website")
        form = await read_form(receive)
        if form is None:
            return _problem(400, "The form is not valid")
        return await action(form)

    async def _configure_network(
        self, network: NetworkConfiguration, scope: Scope, receive: Receive
    ) -> _Response:
        if scope["method"] not in ("GET", "HEAD", "POST"):
            return _wrong_method("GET, HEAD, POST")
        if scope["scheme"] != "https":
            return _problem(403, "The password for this page needs HTTPS")
        if not await self._is_authorized(scope):
            challenge = 'Basic realm="Network settings", charset="UTF-8"'
            return _problem(401, "Wrong user name or password", {"WWW-Authenticate": challenge})
        settings = await network.read()
        mistakes: list[str] = []
        if scope["method"] == "POST":
            if not is_from_own_page(scope):
                return _problem(403, "The form comes from another website")
            form = await read_form(receive)
            if form is None:
                return _problem(400, "The form is not valid")
            has_mdns_setting = settings.is_mdns_enabled is not None
            settings, mistakes = parse_settings(form, has_mdns_setting=has_mdns_setting)
            if not mistakes:
                await network.apply(settings)
                return _Response(303, "text/plain", b"", {"Location": f"{NETWORK_PATH}?saved"})
        content = network_form(settings, mistakes, is_saved=scope.get("query_string") == b"saved")
        document = page("LXI – Network settings", "Network settings", content, self._logo)
        return _page(document, 400 if mistakes else 200)

    async def _is_authorized(self, scope: Scope) -> bool:
        """Check the password that the browser sends with each request (RFC 7617)."""
        assert self._check_password is not None
        kind, _, credentials = (get_header(scope, b"authorization") or "").partition(" ")
        if kind.lower() != "basic":
            return False
        try:
            user, _, password = base64.b64decode(credentials).decode().partition(":")
        except ValueError:
            return False
        # LXI does not allow blank passwords
        if password and await self._check_password(user, password):
            return True
        await asyncio.sleep(_REFUSAL_DELAY)
        return False

    async def _indicate(self, form: dict[str, str]) -> _Response:
        if form.get("indicator") not in ("on", "off"):
            return _problem(400, "The indicator can be on or off")
        assert self._set_indicator is not None
        is_on = form["indicator"] == "on"
        await self._set_indicator(is_on)
        self._is_indicating = is_on
        # The browser loads the page again, and does not repeat the form if the user does that
        return _Response(303, "text/plain", b"", {"Location": "/lxi"})

    async def _read_indicator(self) -> bool | None:
        """Return None if there is no indicator."""
        if self._set_indicator is None:
            return None
        return self._is_indicating if self._get_indicator is None else await self._get_indicator()

    async def _redirect(self, scope: Scope) -> _Response:
        return _Response(307, "text/plain", b"", {"Location": "/lxi"})

    async def _welcome(self, scope: Scope) -> _Response:
        is_indicating = await self._read_indicator()
        network_path = None if self._network is None else NETWORK_PATH
        return _page(welcome_page(self._identify(), self._logo, is_indicating, network_path))

    async def _identification(self, scope: Scope) -> _Response:
        host = get_host(scope)
        if host is None:
            return _problem(400, "The Host header is missing or not valid")
        document = self._identify().to_xml(f"{scope['scheme']}://{host}")
        return _Response(200, "text/xml", document, {"Cache-Control": "no-store"})

    async def _schema(self, scope: Scope) -> _Response:
        return _Response(200, "text/xml", read_schema(), {})

    async def _problem_schema(self, scope: Scope) -> _Response:
        schema = resources.files("lxi_host") / "schemas" / "LXIProblemDetails" / "1.0.xsd"
        return _Response(200, "text/xml", schema.read_bytes(), {})


def _page(document: str, status: int = 200) -> _Response:
    return _Response(status, "text/html; charset=utf-8", document.encode(), _PAGE_HEADERS)


def _wrong_method(allowed: str) -> _Response:
    return _problem(405, f"The allowed methods are {allowed}", {"Allow": allowed})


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
