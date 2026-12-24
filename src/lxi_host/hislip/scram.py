"""The login mechanism SCRAM-SHA-256 (RFC 5802 and RFC 7677).

The client proves that it knows the password without sending it, and the server only stores keys
that do not reveal it. The variant PLUS also proves that nobody sits between the two TLS
connections.
"""

import base64
import hashlib
import hmac
import logging
import re
import secrets
import stringprep
import unicodedata
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Self, override

from .login import MAX_LENGTH, LoginError, Success, log_refusal

MECHANISM = "SCRAM-SHA-256"
DEFAULT_ITERATIONS = 100_000

_SALT_SIZE = 16
_FORMAT = re.compile(rf"{MECHANISM}\$(\d+):([^$:]+)\$([^$:]+):([^$:]+)", re.ASCII)
# The letters, and what follows after them, as RFC 5802 defines them
_FIRST = re.compile(
    r"(?:(n|y)|p=([A-Za-z0-9.-]+)),(?:a=([^,]+))?,(n=([^,]+),r=([!-+\--~]+)(?:,.*)?)"
)
_FINAL = re.compile(r"(c=([^,]+),r=([!-+\--~]+)(?:,.*)?),p=([^,]+)")
_WRONG_ESCAPE = re.compile("=(?!2C|3D)")
# Makes up a salt for unknown users, so that they look like the others
_SECRET = secrets.token_bytes(32)

_logger = logging.getLogger(__name__)

type ScramKeyLookup = Callable[[str], Awaitable[ScramKeys | None]]
"""Called with the user name. Returns the keys, or None if there is no such user."""


@dataclass(frozen=True)
class ScramKeys:
    """What a server has to store about a password."""

    salt: bytes
    iterations: int
    stored_key: bytes = field(repr=False)
    server_key: bytes = field(repr=False)

    @classmethod
    def from_password(cls, password: str, iterations: int = DEFAULT_ITERATIONS) -> Self:
        """Raises a ValueError if the password has characters that are not allowed."""
        salt = secrets.token_bytes(_SALT_SIZE)
        text = prepare(password).encode()
        salted = hashlib.pbkdf2_hmac("sha256", text, salt, iterations)
        return cls.from_salted_password(salted, salt, iterations)

    @classmethod
    def from_salted_password(cls, salted_password: bytes, salt: bytes, iterations: int) -> Self:
        """Use a hash that exists already, made with PBKDF2 and SHA-256.

        This is the default format of Django.
        """
        client_key = _hmac(salted_password, b"Client Key")
        stored_key = hashlib.sha256(client_key).digest()
        return cls(salt, iterations, stored_key, _hmac(salted_password, b"Server Key"))

    @classmethod
    def from_text(cls, text: str) -> Self:
        """Read the format of LXI (LXI API Extended Function 1.1, chapter 23.12.18)."""
        match = _FORMAT.fullmatch(text)
        if match is None:
            raise ValueError("These are not the keys of SCRAM-SHA-256")
        iterations, *values = match.groups()
        salt, stored_key, server_key = (base64.b64decode(value, validate=True) for value in values)
        return cls(salt, int(iterations), stored_key, server_key)

    @override
    def __str__(self) -> str:
        """The keys in the format that from_text() reads."""
        salt, stored_key, server_key = map(_encode, (self.salt, self.stored_key, self.server_key))
        return f"{MECHANISM}${self.iterations}:{salt}${stored_key}:{server_key}"


class Scram:
    """The server side of one login."""

    def __init__(
        self, find_keys: ScramKeyLookup, bindings: Mapping[str, bytes], *, is_plus: bool
    ) -> None:
        """The bindings are what both sides know about the TLS connection."""
        self._find_keys = find_keys
        self._bindings = bindings
        self._is_plus = is_plus
        self._user: str | None = None
        self._keys: ScramKeys | None = None
        self._binding = b""
        self._nonce = ""
        self._messages = ""

    async def answer(self, data: bytes) -> bytes | Success:
        text = data.decode()
        return await self._start(text) if self._user is None else self._finish(self._user, text)

    async def _start(self, text: str) -> bytes:
        match = _FIRST.fullmatch(text)
        if match is None:
            raise ValueError("The first message is not valid")
        flag, name, identity, message, user, nonce = match.groups()
        if (name is not None) != self._is_plus:
            raise ValueError("The mechanism PLUS and the channel binding belong together")
        if flag == "y":
            # Someone in between has removed PLUS from the list of the mechanisms
            raise LoginError("The server does support channel binding")
        binding = b"" if name is None else self._bindings.get(name)
        if binding is None:
            raise LoginError("This channel binding is not supported")
        user = _unescape(user)
        if len(user.encode()) > MAX_LENGTH:
            raise ValueError("The user name is too long")
        if identity is not None and _unescape(identity) != user:
            raise LoginError("Users can't act for someone else")

        try:
            self._keys = await self._find_keys(user)
        except Exception:
            _logger.exception("The SCRAM keys could not be read")
            raise LoginError("The password could not be checked") from None
        self._user = user
        salt = _hmac(_SECRET, user.encode())[:_SALT_SIZE]
        iterations = DEFAULT_ITERATIONS
        if self._keys is not None:
            salt, iterations = self._keys.salt, self._keys.iterations
        self._binding = text.removesuffix(message).encode() + binding
        self._nonce = nonce + secrets.token_urlsafe(24)
        reply = f"r={self._nonce},s={_encode(salt)},i={iterations}"
        self._messages = f"{message},{reply}"
        return reply.encode()

    def _finish(self, user: str, text: str) -> Success:
        match = _FINAL.fullmatch(text)
        if match is None:
            raise ValueError("The final message is not valid")
        message, binding, nonce, proof = match.groups()
        client_proof = base64.b64decode(proof, validate=True)
        if nonce != self._nonce:
            raise ValueError("The nonce is not the one of this login")
        if base64.b64decode(binding, validate=True) != self._binding:
            log_refusal(user)
            raise LoginError("The channel bindings do not match")
        signed = f"{self._messages},{message}".encode()
        if self._keys is not None:
            signature = _hmac(self._keys.stored_key, signed)
            if len(client_proof) == len(signature):
                client_key = bytes(a ^ b for a, b in zip(client_proof, signature, strict=True))
                stored_key = hashlib.sha256(client_key).digest()
                if hmac.compare_digest(stored_key, self._keys.stored_key):
                    verifier = _encode(_hmac(self._keys.server_key, signed))
                    return Success(user, f"v={verifier}".encode())
        log_refusal(user)
        raise LoginError("Wrong user name or password")


def prepare(text: str) -> str:
    """Bring different ways to write the same text into one form (SASLprep, RFC 4013)."""
    text = "".join(
        " " if stringprep.in_table_c12(character) else character
        for character in text
        if not stringprep.in_table_b1(character)
    )
    text = unicodedata.normalize("NFKC", text)
    if not text:
        raise ValueError("The text is empty")
    prohibited = (
        stringprep.in_table_a1,
        stringprep.in_table_c12,
        stringprep.in_table_c21_c22,
        stringprep.in_table_c3,
        stringprep.in_table_c4,
        stringprep.in_table_c5,
        stringprep.in_table_c6,
        stringprep.in_table_c7,
        stringprep.in_table_c8,
        stringprep.in_table_c9,
    )
    if any(is_prohibited(character) for character in text for is_prohibited in prohibited):
        raise ValueError("The text has a character that is not allowed")
    # Text from right to left must not be mixed with the other direction
    if any(map(stringprep.in_table_d1, text)) and (
        any(map(stringprep.in_table_d2, text))
        or not (stringprep.in_table_d1(text[0]) and stringprep.in_table_d1(text[-1]))
    ):
        raise ValueError("The text mixes two directions")
    return text


def _unescape(name: str) -> str:
    if _WRONG_ESCAPE.search(name):
        raise ValueError("The user name has a wrong escape sequence")
    return name.replace("=2C", ",").replace("=3D", "=")


def _hmac(key: bytes, message: bytes) -> bytes:
    return hmac.digest(key, message, "sha256")


def _encode(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")
