"""The user name and password that a client sends with each request (RFC 7617)."""

import asyncio
import base64
from collections.abc import Awaitable, Callable

from .forms import Scope, get_header
from .response import Response, problem

# Slows down those who try many passwords
_REFUSAL_DELAY = 1


async def refuse_unauthorized(
    scope: Scope,
    realm: str,
    check_password: Callable[[str, str], Awaitable[bool]],
    check_key: Callable[[str], Awaitable[bool]] | None = None,
) -> Response | None:
    """Return the answer for a client that has no access, or None if it has."""
    if scope["scheme"] != "https":
        return problem(403, "A password or key needs HTTPS")
    key = get_header(scope, b"x-api-key")
    if key and check_key is not None and await check_key(key):
        return None
    credentials = _read_credentials(scope)
    if credentials is not None and await check_password(*credentials):
        return None
    if key or credentials is not None:
        await asyncio.sleep(_REFUSAL_DELAY)
    challenge = f'Basic realm="{realm}", charset="UTF-8"'
    return problem(401, "Wrong user name or password", {"WWW-Authenticate": challenge})


def _read_credentials(scope: Scope) -> tuple[str, str] | None:
    kind, _, credentials = (get_header(scope, b"authorization") or "").partition(" ")
    if kind.lower() != "basic":
        return None
    try:
        user, _, password = base64.b64decode(credentials).decode().partition(":")
    except ValueError:
        return None
    # LXI does not allow blank passwords
    return (user, password) if password else None
