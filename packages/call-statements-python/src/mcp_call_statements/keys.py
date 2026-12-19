"""Signing keys and the JWK Set a server publishes at its `keys` URL (Key Set)."""

from __future__ import annotations

import base64
import ipaddress
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

__all__ = [
    "OBSERVER",
    "SigningKey",
    "b64url_decode",
    "b64url_encode",
    "is_loopback_http",
    "jwk_set",
    "validate_keys_url",
]

OBSERVER = "observer"


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    if not isinstance(text, str) or "=" in text:
        raise ValueError("not unpadded base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass
class SigningKey:
    """An Ed25519 key that signs call statements, with the members the key set publishes for it.

    `nbf` and `exp` are seconds since the epoch; the key is valid from `nbf` (inclusive) to
    `exp` (exclusive). The key signs statements only if `roles` includes `observer`.
    """

    kid: str
    signer: Ed25519PrivateKey
    nbf: int
    exp: int
    roles: Sequence[str] = field(default_factory=lambda: [OBSERVER])
    revoked: bool = False

    alg = "Ed25519"

    @classmethod
    def generate(cls, kid: str, *, nbf: int, exp: int, roles: Sequence[str] = (OBSERVER,)) -> SigningKey:
        return cls(kid=kid, signer=Ed25519PrivateKey.generate(), nbf=nbf, exp=exp, roles=list(roles))

    @classmethod
    def from_seed(cls, kid: str, seed: bytes, *, nbf: int, exp: int, roles: Sequence[str] = (OBSERVER,)) -> SigningKey:
        """A key from its 32-byte RFC 8032 seed, for keys loaded from storage and for test vectors."""
        return cls(kid=kid, signer=Ed25519PrivateKey.from_private_bytes(seed), nbf=nbf, exp=exp, roles=list(roles))

    def public_bytes(self) -> bytes:
        return self.signer.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    def sign_hex(self, data: bytes) -> str:
        return self.signer.sign(data).hex()

    def public_jwk(self) -> dict[str, Any]:
        """The key's JWK (RFC 8037), with this extension's `roles`, `nbf`, `exp` and `revoked`."""
        return {
            "kty": "OKP",
            "crv": "Ed25519",
            "x": b64url_encode(self.public_bytes()),
            "kid": self.kid,
            "alg": self.alg,
            "use": "sig",
            "roles": list(self.roles),
            "nbf": self.nbf,
            "exp": self.exp,
            "revoked": self.revoked,
        }


def jwk_set(keys: Sequence[SigningKey], extra: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """The JWK Set (RFC 7517 section 5) to serve at the `keys` URL.

    `extra` holds published public keys the server no longer signs with (a rotated or revoked
    key stays listed, with `revoked: true`, so that checkers can tell why its statements fail).
    """
    return {"keys": [k.public_jwk() for k in keys] + [dict(k) for k in extra]}


_LOOPBACK_NAMES = {"localhost"}


def is_loopback_http(url: str) -> bool:
    """Whether `url` is plain HTTP to localhost, 127.0.0.0/8 or [::1]."""
    parts = urlsplit(url)
    if parts.scheme != "http" or not parts.hostname:
        return False
    host = parts.hostname.lower()
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_keys_url(url: str, *, allow_loopback_http: bool = True) -> str:
    """Check the server's `keys` setting: an HTTPS URL, or plain HTTP to a loopback host.

    Plain HTTP is for a server running on the same machine as its tests (the conformance
    fixture, for one). A client still fetches key sets over HTTPS only, unless told otherwise.
    """
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return url
    if allow_loopback_http and is_loopback_http(url):
        return url
    raise ValueError(f"keys must be an HTTPS URL (or plain HTTP to a loopback host): {url!r}")
