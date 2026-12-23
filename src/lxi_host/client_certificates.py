"""Lets clients prove with a certificate who they are, instead of a password (mutual TLS)."""

import logging
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

type UserLookup = Callable[[str, bytes], Awaitable[str | None]]
"""Called with the common name in the certificate, which can be empty, and the certificate in the
DER format. Returns the name of the user, or None to refuse the login."""

_logger = logging.getLogger(__name__)


async def _use_common_name(name: str, certificate: bytes) -> str | None:
    return name or None


@dataclass(frozen=True)
class ClientCertificates:
    """The certificates that a server accepts from its clients."""

    trusted: Path
    """A PEM file with the authorities that sign the certificates, or with single certificates."""
    find_user: UserLookup = _use_common_name
    """By default, the common name is the user name, and each trusted certificate may log in."""

    def add_to(self, context: ssl.SSLContext, *, are_required: bool) -> None:
        """Let the server ask its clients. Raises an OSError if the file has the wrong content."""
        context.load_verify_locations(self.trusted)
        context.verify_mode = ssl.CERT_REQUIRED if are_required else ssl.CERT_OPTIONAL
        # Needed for certificates that are in the file themselves, without their authority
        context.verify_flags |= ssl.VerifyFlags.VERIFY_X509_PARTIAL_CHAIN

    async def identify(self, connection: ssl.SSLObject) -> str | None:
        """Return the user, or None if there is no certificate or the login is refused."""
        certificate = connection.getpeercert(binary_form=True)
        details = connection.getpeercert()
        if certificate is None or details is None:
            return None
        subject = cast(tuple[tuple[tuple[str, str], ...], ...], details.get("subject", ()))
        names = [value for part in subject for key, value in part if key == "commonName"]
        name = names[0] if len(names) == 1 else ""
        try:
            user = await self.find_user(name, certificate)
        except Exception:
            _logger.exception("The check of a client certificate failed")
            return None
        if user is None:
            _logger.warning("Login with the certificate of %r refused", name)
        return user
