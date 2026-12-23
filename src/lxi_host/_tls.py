"""TLS settings that all servers of this library share."""

import ssl
from pathlib import Path

# What NIST SP 800-52 Rev. 2 permits and BSI TR-02102-2 (2026-01) recommends, without the old CBC
# mode
_TLS12_CIPHERS = "ECDHE+AESGCM"
_TLS13_CIPHERS = "TLS_AES_256_GCM_SHA384:TLS_AES_128_GCM_SHA256"
# The key exchange. BSI TR-02102-2 doesn't list X25519, which is the default. Every client with
# TLS 1.3 has to support this curve, and Python before 3.15 can only set a single one.
_CURVE = "prime256v1"


def create_ssl_context(certificate: Path, key: Path) -> ssl.SSLContext:
    """Raises an OSError if a file can't be read or has the wrong content."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    # LXI Device Specification 1.6.2, chapter 9.1
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # BSI TR-02102-2, chapter 3.3.4.1
    context.options |= ssl.OP_NO_RENEGOTIATION
    context.set_ecdh_curve(_CURVE)
    context.set_ciphers(_TLS12_CIPHERS)
    # Only Python 3.15 and newer can change the ones of TLS 1.3. The older versions also accept
    # ChaCha20-Poly1305, but only from clients that offer nothing else.
    set_tls13_ciphers = getattr(context, "set_ciphersuites", None)
    if set_tls13_ciphers is not None:
        set_tls13_ciphers(_TLS13_CIPHERS)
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
