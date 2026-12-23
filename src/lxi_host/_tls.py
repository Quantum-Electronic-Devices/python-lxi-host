"""TLS settings that all servers of this library share."""

import hashlib
import logging
import re
import ssl
from pathlib import Path

# What NIST SP 800-52 Rev. 2 permits and BSI TR-02102-2 (2026-01) recommends, without the old CBC
# mode
_TLS12_CIPHERS = "ECDHE+AESGCM"
_TLS13_CIPHERS = "TLS_AES_256_GCM_SHA384:TLS_AES_128_GCM_SHA256"
# The key exchange. BSI TR-02102-2 doesn't list X25519, which is the default. Every client with
# TLS 1.3 has to support this curve, and Python before 3.15 can only set a single one.
_CURVE = "prime256v1"

_CERTIFICATE = re.compile(f"{ssl.PEM_HEADER}.*?{ssl.PEM_FOOTER}", re.DOTALL)
# The object identifiers of all RSA signatures start with 1.2.840.113549.1.1. Only number 10 uses
# the padding PSS, all others use PKCS #1 v1.5.
_RSA = bytes.fromhex("2a864886f70d0101")
_RSA_PSS = _RSA + b"\x0a"
# Those of the signatures that do not use SHA-256
_SIGNATURE_HASHES = {
    _RSA + b"\x0c": "sha384",
    _RSA + b"\x0d": "sha512",
    bytes.fromhex("2a8648ce3d040303"): "sha384",  # ECDSA
    bytes.fromhex("2a8648ce3d040304"): "sha512",
}

_logger = logging.getLogger(__name__)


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
    _check_signatures(certificate)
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


def _check_signatures(path: Path) -> None:
    """Warn about certificates that the BSI doesn't recommend any more.

    They still work, because many certificate authorities sign this way.
    """
    for pem in _CERTIFICATE.findall(path.read_text(encoding="ascii", errors="replace")):
        algorithm = _find_signature_algorithm(ssl.PEM_cert_to_DER_cert(pem))
        if algorithm.startswith(_RSA) and algorithm != _RSA_PSS:
            _logger.warning(
                "%s has a certificate that is signed with RSA and PKCS #1 v1.5. BSI TR-02102-2 "
                "recommends this only until 2025. Use a certificate signed with ECDSA or RSA-PSS.",
                path,
            )
            return


def end_point_binding(certificate: Path) -> bytes:
    """Return the hash of the certificate that identifies this end of the connection (RFC 5929).

    The hash function is the one of the signature, but at least SHA-256.
    """
    match = _CERTIFICATE.search(certificate.read_text(encoding="ascii", errors="replace"))
    assert match is not None, "The file was loaded before, so it has a certificate"
    der = ssl.PEM_cert_to_DER_cert(match[0])
    return hashlib.new(
        _SIGNATURE_HASHES.get(_find_signature_algorithm(der), "sha256"), der
    ).digest()


def _find_signature_algorithm(der: bytes) -> bytes:
    """Return the object identifier of the algorithm that has signed the certificate."""
    # A certificate consists of its content, the signature algorithm and the signature
    content, _ = _find_value(der, 0)
    _, end_of_content = _find_value(der, content)
    algorithm, _ = _find_value(der, end_of_content)
    start, end = _find_value(der, algorithm)
    return der[start:end]


def _find_value(der: bytes, position: int) -> tuple[int, int]:
    """Return where the value of an ASN.1 element starts and ends."""
    length = der[position + 1]
    start = position + 2
    if length >= 0x80:
        size = length - 0x80
        length = int.from_bytes(der[start : start + size], "big")
        start += size
    return start, start + length
