"""The forms that a browser sends."""

from collections.abc import Awaitable, Callable, Iterable, MutableMapping
from typing import NotRequired, TypedDict, cast
from urllib.parse import parse_qsl, urlsplit

type Message = MutableMapping[str, object]
"""What ASGI servers and applications send to each other, and also the scope of a request."""
type Receive = Callable[[], Awaitable[Message]]


class Scope(TypedDict):
    """The parts of the scope of an HTTP request that are used here."""

    method: str
    scheme: str
    path: str
    raw_path: bytes
    query_string: bytes
    headers: Iterable[tuple[bytes, bytes]]
    server: NotRequired[tuple[str, int | None] | None]


class _Request(TypedDict):
    """A part of the content of an HTTP request."""

    body: NotRequired[bytes]
    more_body: NotRequired[bool]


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


async def read_body(receive: Receive, max_size: int) -> bytes | None:
    """Return the content of a request, or None if it is too long or incomplete."""
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return None
        request = cast(_Request, message)
        body += request.get("body", b"")
        if len(body) > max_size:
            return None
        if not request.get("more_body", False):
            return bytes(body)


async def read_form(receive: Receive) -> dict[str, str] | None:
    """Return the fields of the form, or None if it is not valid."""
    body = await read_body(receive, _MAX_SIZE)
    if body is None:
        return None
    try:
        return dict(parse_qsl(body.decode("ascii"), keep_blank_values=True, errors="strict"))
    except ValueError:
        return None
