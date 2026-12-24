"""The login mechanisms of HiSLIP (IVI-6.5). They come from SASL (RFC 4422)."""

import logging
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from ..client_certificates import ClientCertificates

type PasswordCheck = Callable[[str, str], Awaitable[bool]]
"""Called with the user name and the password. Returns True if the user may log in."""

MAX_LENGTH = 255

_logger = logging.getLogger(__name__)


class LoginError(Exception):
    """The login is refused. The client sees the text."""


@dataclass(frozen=True)
class Success:
    """The end of a login."""

    user: str | None
    """None for an anonymous user."""
    data: bytes = b""
    """What the client needs to check the server, if the mechanism can do this."""


def log_refusal(user: str) -> None:
    """Leave a trace of those who try passwords."""
    _logger.warning("Login of %r refused", user)


class Mechanism(Protocol):
    """One login of one client."""

    async def answer(self, data: bytes) -> bytes | Success:
        """Return the next question to the client, or the end of the login.

        Raises LoginError if the login is refused, and ValueError if the data makes no sense.
        """
        ...


class Anonymous:
    """Everyone can log in without a password (RFC 4505)."""

    async def answer(self, data: bytes) -> Success:
        if len(data) > MAX_LENGTH:
            raise ValueError("The name is too long")
        # The client can say who it is, but nobody has checked that
        _logger.info("Anonymous login of %r", data.decode())
        return Success(None)


class Plain:
    """The client sends the user name and the password as they are (RFC 4616)."""

    def __init__(self, check_password: PasswordCheck) -> None:
        self._check_password = check_password

    async def answer(self, data: bytes) -> Success:
        identity, user, password = data.decode().split("\0")
        for text in user, password:
            if not 0 < len(text.encode()) <= MAX_LENGTH:
                raise ValueError(f"Names and passwords have 1 to {MAX_LENGTH} bytes")
        if identity not in ("", user):
            raise LoginError("Users can't act for someone else")
        try:
            is_correct = await self._check_password(user, password)
        except Exception:
            _logger.exception("The password check failed")
            raise LoginError("The password could not be checked") from None
        if not is_correct:
            log_refusal(user)
            raise LoginError("Wrong user name or password")
        return Success(user)


class External:
    """The client has proven who it is with its certificate (RFC 4422, appendix A)."""

    def __init__(self, certificates: ClientCertificates, connection: ssl.SSLObject) -> None:
        self._certificates = certificates
        self._connection = connection

    async def answer(self, data: bytes) -> Success:
        identity = data.decode()
        user = await self._certificates.identify(self._connection)
        if user is None:
            raise LoginError("The certificate may not log in")
        if identity not in ("", user):
            raise LoginError("Users can't act for someone else")
        return Success(user)
