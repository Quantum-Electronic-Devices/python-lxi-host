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
