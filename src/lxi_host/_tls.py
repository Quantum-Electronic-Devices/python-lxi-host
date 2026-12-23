"""TLS settings that all servers of this library share."""

import ssl
from pathlib import Path


def create_ssl_context(certificate: Path, key: Path) -> ssl.SSLContext:
    """Raises an OSError if a file can't be read or has the wrong content."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    # LXI Device Specification 1.6.2, chapter 9.1
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate, key)
    return context


class ReplaceableContext:
    """Lets a server that is running use other TLS settings, such as a new certificate."""

    def __init__(self, context: ssl.SSLContext) -> None:
        self.listening = context
        """The context for the server itself, which can't be given another one while it runs."""
        self._newest = context
        # Python calls this at the start of each connection
        context.sni_callback = self._use_newest

    def replace(self, context: ssl.SSLContext) -> None:
        """Use the context for new connections."""
        self._newest = context

    def _use_newest(
        self, connection: ssl.SSLObject | ssl.SSLSocket, name: str | None, context: ssl.SSLContext
    ) -> None:
        connection.context = self._newest
