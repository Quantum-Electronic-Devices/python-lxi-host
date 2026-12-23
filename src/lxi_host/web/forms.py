"""The forms that a browser sends."""

from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any
from urllib.parse import parse_qsl, urlsplit

type Scope = MutableMapping[str, Any]
type Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]

_MAX_SIZE = 65536


def get_header(scope: Scope, name: bytes) -> str | None:
    """Return the value of a header, or None if it is missing or not unique."""
    values = [value.decode("latin-1") for key, value in scope["headers"] if key == name]
    return values[0] if len(values) == 1 else None


def is_from_own_page(scope: Scope) -> bool:
    """False if a page of another website has sent the form.

    Browsers send passwords and forms to this device for every page that asks them to, and say where
    the request comes from. Other programs do not say it, but nobody can misuse them this way.
    """
    site = get_header(scope, b"sec-fetch-site")
    if site is not None:
        return site in ("same-origin", "none")
    origin = get_header(scope, b"origin")
    return origin is None or urlsplit(origin).netloc == get_header(scope, b"host")


async def read_form(receive: Receive) -> dict[str, str] | None:
    """Return the fields of the form, or None if it is not valid."""
    body = b""
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return None
        body += message.get("body", b"")
        if len(body) > _MAX_SIZE:
            return None
        if not message.get("more_body", False):
            break
    try:
        return dict(parse_qsl(body.decode("ascii"), keep_blank_values=True, errors="strict"))
    except ValueError:
        return None
