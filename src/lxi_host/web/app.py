"""Answers the web requests that LXI defines (LXI Device Specification 1.6.2, chapters 9 and 10)."""

import re
from collections.abc import Awaitable, Callable
from functools import partial
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple, Protocol, cast

from ..identification import SCHEMA_PATH, Identification, read_schema
from ..ptp import ClockStatus
from .api import (
    ConfigurationApi,
    DeviceSettings,
    GetPending,
    is_service_enabled,
    read_with_mode,
)
from .authentication import refuse_unauthorized
from .certificates import CertificateApi
from .forms import Message, Receive, Scope, get_header, is_from_own_page, read_form
from .network import NETWORK_PATH, NetworkConfiguration, network_form, parse_settings
from .pages import page, read_logo, welcome_page
from .problem import PROBLEM_SCHEMA_PATH
from .response import Response, problem, wrong_method
from .sync import SYNC_PATH, SyncConfiguration, parse_sync_settings, sync_form

if TYPE_CHECKING:
    from ..certificate_store import CertificateStore

type Send = Callable[[Message], Awaitable[None]]
type ReadClock = Callable[[], Awaitable[ClockStatus]]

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


class _Configuration[Settings](Protocol):
    async def read(self) -> Settings: ...
    async def apply(self, settings: Settings) -> None: ...


class _Show[Settings](Protocol):
    def __call__(self, settings: Settings, mistakes: list[str], /, *, is_saved: bool) -> str: ...


class _SettingsPage[Settings](NamedTuple):
    path: str
    title: str
    configuration: _Configuration[Settings]
    parse: Callable[[dict[str, str], Settings], tuple[Settings, list[str]]]
    show: _Show[Settings]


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
        settings: DeviceSettings | None = None,
        get_pending: GetPending | None = None,
        certificates: "CertificateStore | None" = None,
        sync: SyncConfiguration | None = None,
        read_clock: ReadClock | None = None,
        logo: Path | None = None,
    ) -> None:
        """The first function is called for each request, so its answer can change at any time.

        The second one turns the LAN status indicator on or off, for example a blinking light. LXI
        requires it, so that people can find the device that belongs to the page.
        The third one returns whether it is on. Without it, the page shows what was last chosen
        there, which is wrong if something else also turns the indicator on or off.

        LXI also requires a page for the network settings, protected with a password. The password
        check gets the user name and the password, and returns True if they are right.

        The settings are for the LXI API, with which other programs read and change them. The page
        for the network settings then has the same users, instead of a password check of its own.
        If the device doesn't use new settings at once, get_pending returns what it still has to do,
        or None once it is ready. It is called after each change, and when a client asks.
        With the certificates, they can also give the device a new one.

        A device with events, a trigger bus or IEEE 1588 needs a page for their settings, which sync
        reads and changes. It has the same password. With IEEE 1588, read_clock returns what the
        pages tell about the clock.

        LXI requires its logo on the pages. The LXI Consortium licenses it to manufacturers, so it
        is not part of this library.
        """
        if get_indicator is not None and set_indicator is None:
            raise ValueError("Without a way to set the indicator, the page doesn't show it")
        if settings is not None:
            if check_password is not None:
                raise ValueError("The settings already have a password check")
            # LXI Security has no other password for this page
            check_password = settings.check_password
        if network is not None and check_password is None:
            raise ValueError("The network settings need a password check")
        if sync is not None and check_password is None:
            raise ValueError("The synchronization settings need a password check")
        if read_clock is not None and sync is None:
            raise ValueError("LXI requires the synchronization settings for the clock")
        if get_pending is not None and settings is None:
            raise ValueError("Only the settings can be pending")
        if certificates is not None and settings is None:
            raise ValueError("The certificates need the settings, which check the password")
        self._identify = identify
        self._network = network
        self._sync = sync
        self._read_clock = read_clock
        self._check_password = check_password
        self._set_indicator = set_indicator
        self._get_indicator = get_indicator
        self._is_indicating = False
        self._settings = settings
        self._api = {} if settings is None else ConfigurationApi(settings, get_pending).handlers
        self._certificates = (
            None
            if certificates is None or settings is None
            else CertificateApi(certificates, settings)
        )
        self._logo = None if logo is None else read_logo(logo)
        self._routes: dict[str, Callable[[Scope], Awaitable[Response]]] = {
            "/": self._redirect,
            "/lxi": self._welcome,
            "/lxi/": self._welcome,
            "/lxi/identification": self._identification,
            SCHEMA_PATH: self._schema,
            _OLD_SCHEMA_PATH: self._schema,
            PROBLEM_SCHEMA_PATH: self._problem_schema,
        }
        # What the forms on the pages do
        self._actions: dict[str, Callable[[dict[str, str]], Awaitable[Response]]] = {}
        if set_indicator is not None:
            self._actions = {"/lxi": self._indicate, "/lxi/": self._indicate}

    async def __call__(self, scope: Message, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await _run_lifespan(receive, send)
            return
        if scope["type"] != "http":
            raise ValueError(f"The protocol {scope['type']} is not supported")
        request = cast(Scope, scope)
        response = await self._respond(request, receive)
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
        body = b"" if request["method"] == "HEAD" else response.body
        await send({"type": "http.response.body", "body": body})

    async def _respond(self, scope: Scope, receive: Receive) -> Response:
        if self._settings is not None and (service := self._get_service(scope["path"])):
            configuration = await self._settings.read_common()
            if not is_service_enabled(configuration, scope, service):
                return problem(404, f"{service} is turned off")
        if scope["path"] == NETWORK_PATH and self._network is not None:
            settings_page = _SettingsPage(
                NETWORK_PATH, "Network settings", self._network, parse_settings, network_form
            )
            return await self._configure(settings_page, scope, receive)
        if scope["path"] == SYNC_PATH and self._sync is not None:
            clock = None if self._read_clock is None else await self._read_clock()
            show = partial(sync_form, clock)
            title = "Synchronization settings"
            sync_page = _SettingsPage(SYNC_PATH, title, self._sync, parse_sync_settings, show)
            return await self._configure(sync_page, scope, receive)
        api_handler = self._api.get(scope["path"])
        if api_handler is None and self._certificates is not None:
            api_handler = self._certificates.find(scope["path"])
        if api_handler is not None:
            return await api_handler(scope, receive)
        handler = self._routes.get(scope["path"])
        if handler is None:
            return problem(404, "There is no such page")
        if scope["method"] in ("GET", "HEAD"):
            return await handler(scope)
        action = self._actions.get(scope["path"])
        if scope["method"] != "POST" or action is None:
            return wrong_method("GET, HEAD" if action is None else "GET, HEAD, POST")
        if not is_from_own_page(scope):
            return problem(403, "The form comes from another website")
        form = await read_form(receive)
        if form is None:
            return problem(400, "The form is not valid")
        return await action(form)

    def _get_service(self, path: str) -> str | None:
        """Return the name that LXI Security has for this part of the web server.

        The identification doesn't belong to any, so it is always there.
        """
        if path in ("/", "/lxi", "/lxi/", NETWORK_PATH, SYNC_PATH):
            return "Human-Interface"
        return "API-LXISecurity" if path in self._api or path.startswith("/lxi/api/") else None

    async def _configure[Settings](
        self, settings_page: _SettingsPage[Settings], scope: Scope, receive: Receive
    ) -> Response:
        if scope["method"] not in ("GET", "HEAD", "POST"):
            return wrong_method("GET, HEAD, POST")
        assert self._check_password is not None
        refusal = await refuse_unauthorized(scope, settings_page.title, self._check_password)
        if refusal is not None:
            return refusal
        settings = await settings_page.configuration.read()
        mistakes: list[str] = []
        if scope["method"] == "POST":
            if not is_from_own_page(scope):
                return problem(403, "The form comes from another website")
            form = await read_form(receive)
            if form is None:
                return problem(400, "The form is not valid")
            settings, mistakes = settings_page.parse(form, settings)
            if not mistakes:
                await settings_page.configuration.apply(settings)
                return Response(303, "text/plain", b"", {"Location": f"{settings_page.path}?saved"})
        is_saved = scope.get("query_string") == b"saved"
        content = settings_page.show(settings, mistakes, is_saved=is_saved)
        document = page(f"LXI – {settings_page.title}", settings_page.title, content, self._logo)
        return _page(document, 400 if mistakes else 200)

    async def _indicate(self, form: dict[str, str]) -> Response:
        if form.get("indicator") not in ("on", "off"):
            return problem(400, "The indicator can be on or off")
        assert self._set_indicator is not None
        is_on = form["indicator"] == "on"
        await self._set_indicator(is_on)
        self._is_indicating = is_on
        # The browser loads the page again, and does not repeat the form if the user does that
        return Response(303, "text/plain", b"", {"Location": "/lxi"})

    async def _read_indicator(self) -> bool | None:
        """Return None if there is no indicator."""
        if self._set_indicator is None:
            return None
        return self._is_indicating if self._get_indicator is None else await self._get_indicator()

    async def _redirect(self, scope: Scope) -> Response:
        return Response(307, "text/plain", b"", {"Location": "/lxi"})

    async def _welcome(self, scope: Scope) -> Response:
        is_indicating = await self._read_indicator()
        is_unsecure = False
        if self._settings is not None:
            configuration = await read_with_mode(self._settings)
            is_unsecure = any(interface.unsecure_mode for interface in configuration.interfaces)
        links = {}
        if self._network is not None:
            links["Network settings"] = NETWORK_PATH
        if self._sync is not None:
            links["Synchronization settings"] = SYNC_PATH
        clock = None if self._read_clock is None else await self._read_clock()
        return _page(
            welcome_page(self._identify(), self._logo, is_indicating, links, is_unsecure, clock)
        )

    async def _identification(self, scope: Scope) -> Response:
        host = get_host(scope)
        if host is None:
            return problem(400, "The Host header is missing or not valid")
        document = self._identify().to_xml(f"{scope['scheme']}://{host}")
        return Response(200, "text/xml", document, {"Cache-Control": "no-store"})

    async def _schema(self, scope: Scope) -> Response:
        return Response(200, "text/xml", read_schema(), {})

    async def _problem_schema(self, scope: Scope) -> Response:
        schema = resources.files("lxi_host") / "schemas" / "LXIProblemDetails" / "1.0.xsd"
        return Response(200, "text/xml", schema.read_bytes(), {})


def _page(document: str, status: int = 200) -> Response:
    return Response(status, "text/html; charset=utf-8", document.encode(), _PAGE_HEADERS)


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
