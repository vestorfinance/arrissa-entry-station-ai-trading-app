"""
Request signing for the Exness Trader API (sign version 1).

Every request carries six `EXN-*` headers. The one that proves who sent it is an
Ed25519 signature over a small JSON payload describing the request: the key,
the idempotency key, a millisecond timestamp, the method, the exact path WITH
its query string, and a SHA-256 hash of the exact body bytes.

The rules that bite, all from Exness's own guide:

* Serialise the payload ONCE and sign those very bytes. Re-serialising "the same"
  JSON can reorder or re-space it, and the signature then covers bytes the
  server never sees.
* The signed path is the path and query exactly as transmitted. Anything that
  re-encodes the query after signing (an HTTP library "normalising" a URL) makes
  a correct signature fail.
* An empty body is hashed as the empty byte string, not "{}" or "null".
* Reads send an EMPTY `EXN-IDEMPOTENCY-KEY` header (present, empty). Writes send
  a non-empty key of 5-128 characters from [A-Za-z0-9._~-].

`Signer` is checked against Exness's published test vector in the tests.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

SIGN_VERSION = 1
EMPTY_BODY_HASH = "47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU"

_PEM_HEAD = "-----BEGIN PRIVATE KEY-----"
_PEM_TAIL = "-----END PRIVATE KEY-----"
_HEX128 = re.compile(r"^[0-9a-fA-F]{128}$")
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9._~-]{5,128}$")
API_KEY = re.compile(r"^\S{6,256}$")


class KeyFormatError(ValueError):
    """The private key is not one of the two formats Exness issues."""


def b64url(raw: bytes) -> str:
    """base64url without padding, the encoding of EXN-DATA, EXN-SIGN and body_hash."""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def body_hash(body: bytes) -> str:
    return b64url(hashlib.sha256(body or b"").digest())


def _pem_from_flattened(text: str) -> str:
    """A PEM key whose line breaks were lost on the way here.

    Pasting a multi-line key into a single-line form field turns every newline
    into nothing or a space, and the PEM loader then refuses a key that is
    perfectly good. The body is base64, so whitespace inside it carries no
    meaning: take what is between the markers and lay it out again.
    """
    body = text.split(_PEM_HEAD, 1)[1].split(_PEM_TAIL, 1)[0]
    body = re.sub(r"\s+", "", body)
    lines = [body[i:i + 64] for i in range(0, len(body), 64)]
    return "\n".join([_PEM_HEAD, *lines, _PEM_TAIL]) + "\n"


def load_signing_key(text: str) -> Ed25519PrivateKey:
    """An Ed25519 private key from either format Exness documents.

    * 128 hex characters: what Key Management gives you when Exness generates
      the pair. The first 32 bytes are the seed, the last 32 the public key, and
      the two are checked against each other so a key mangled in transit fails
      here, plainly, instead of as "invalid signature" on every request.
    * Unencrypted PKCS#8 PEM: what OpenSSL writes when you generate your own.

    64 hex characters (the seed alone) is accepted too: it is the same secret.
    """
    t = (text or "").strip().strip('"').strip("'").strip()
    if not t:
        raise KeyFormatError("No private key given.")
    if _PEM_HEAD in t:
        if _PEM_TAIL not in t:
            raise KeyFormatError("The PEM key is cut short: its END line is missing.")
        try:
            key = serialization.load_pem_private_key(_pem_from_flattened(t).encode(), password=None)
        except Exception as e:
            raise KeyFormatError(f"The PEM key could not be read: {e}") from None
        if not isinstance(key, Ed25519PrivateKey):
            raise KeyFormatError("That PEM key is not an Ed25519 key.")
        return key
    compact = re.sub(r"\s+", "", t)
    if _HEX128.match(compact):
        raw = bytes.fromhex(compact)
        key = Ed25519PrivateKey.from_private_bytes(raw[:32])
        pub = key.public_key().public_bytes(serialization.Encoding.Raw,
                                            serialization.PublicFormat.Raw)
        if pub != raw[32:]:
            raise KeyFormatError("The private key's second half does not match its first: "
                                 "it was changed or cut on the way here. Copy it again.")
        return key
    if _HEX64.match(compact):
        return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(compact))
    raise KeyFormatError("Expected the 128-character hex key from Key Management, "
                         "or an unencrypted PKCS#8 PEM key.")


def public_key_spki_b64(key: Ed25519PrivateKey) -> str:
    """The public half in the format Key Management registers: DER
    SubjectPublicKeyInfo, standard padded base64, one line."""
    der = key.public_key().public_bytes(serialization.Encoding.DER,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode("ascii")


def new_idempotency_key(prefix: str = "es") -> str:
    """A fresh write key: 5-128 characters of [A-Za-z0-9._~-]."""
    prefix = re.sub(r"[^A-Za-z0-9._~-]", "", prefix)[:24] or "es"
    return f"{prefix}-{secrets.token_hex(12)}"


class Signer:
    """Builds the six EXN-* headers for one request.

    Holds the loaded key, never the text it came from, and has no `__repr__`
    that could print either: a signer that ends up in a log must not take the
    key with it.
    """

    __slots__ = ("api_key", "_key")

    def __init__(self, api_key: str, private_key):
        api_key = (api_key or "").strip()
        if not API_KEY.match(api_key):
            raise ValueError("The API key identifier looks wrong (it starts exnsk-).")
        self.api_key = api_key
        self._key = (private_key if isinstance(private_key, Ed25519PrivateKey)
                     else load_signing_key(private_key))

    def __repr__(self):
        return f"Signer(api_key={self.api_key[:10]}…)"

    def payload(self, method: str, path_with_query: str, body: bytes = b"",
                idempotency_key: str = "", timestamp_ms: int | None = None) -> bytes:
        ts = int(timestamp_ms if timestamp_ms is not None else time.time() * 1000)
        return json.dumps({
            "api_key": self.api_key,
            "idempotency_key": idempotency_key or "",
            "timestamp": ts,
            "sign_version": SIGN_VERSION,
            "method": method.upper(),
            "path": path_with_query,
            "body_hash": body_hash(body),
        }, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    def headers(self, method: str, path_with_query: str, body: bytes = b"",
                idempotency_key: str = "", timestamp_ms: int | None = None) -> dict:
        if not path_with_query.startswith("/"):
            raise ValueError("Sign the path, not a full URL.")
        if idempotency_key and not IDEMPOTENCY_KEY.match(idempotency_key):
            raise ValueError("Idempotency key must be 5-128 characters of A-Z a-z 0-9 . _ - ~")
        raw = self.payload(method, path_with_query, body, idempotency_key, timestamp_ms)
        ts = json.loads(raw)["timestamp"]
        return {
            "EXN-API-KEY": self.api_key,
            "EXN-IDEMPOTENCY-KEY": idempotency_key or "",
            "EXN-TIMESTAMP": str(ts),
            "EXN-SIGN-VERSION": str(SIGN_VERSION),
            "EXN-DATA": b64url(raw),
            "EXN-SIGN": b64url(self._key.sign(raw)),
        }
