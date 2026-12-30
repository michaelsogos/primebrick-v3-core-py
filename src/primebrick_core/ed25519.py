"""
ed25519.py — Primebrick ed25519 signature primitives (python implementation).

Contract: primebrick-v3-fabric-spec `spec/signature-ed25519.md` + golden
corpus `golden/signature-ed25519/vectors.json` — the byte-exact reference is
the TypeScript implementation `primebrick-v3-sdk/src/crypto/ed25519-web.ts`;
this module is measured against the same corpus by the central harness,
never transliterated from the fixtures.

Hard contract points encoded here:

- seeds are 32 raw bytes, public keys 32 raw bytes, signatures 64 raw bytes;
  ed25519 is deterministic — same key + same message = same signature,
  bit for bit, in every language;
- verify mismatch is boolean False, NEVER an exception — the cryptography
  library raises InvalidSignature on mismatch, which is an ordinary outcome
  and is converted to False at this boundary. Exceptions are reserved for
  malformed input lengths and carry the stable machine codes
  ED25519_INVALID_SEED_LENGTH / ED25519_INVALID_PUBLIC_KEY_LENGTH /
  ED25519_INVALID_SIGNATURE_LENGTH;
- fingerprint = lowercase hex SHA-256 of the raw 32-byte public key — the
  operator-facing string compared at install time (TOFU).

Dependency note: `cryptography` is the pre-ratified python crypto dependency
(fabric_crypto.py doctrine, pinned 51.0.1 — already present in the dev image,
measured in the arch-module-certification census).
"""

from __future__ import annotations

import hashlib

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

__all__ = [
    "Ed25519InputError",
    "derive_public",
    "sign",
    "verify",
    "fingerprint_hex",
]


class Ed25519InputError(ValueError):
    """Malformed input length — the message carries the stable machine code
    (ED25519_INVALID_*_LENGTH) which is the contractual part."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _assert_length(data: bytes, expected: int, code: str, what: str) -> None:
    if len(data) != expected:
        raise Ed25519InputError(code, f"{what} must be exactly {expected} bytes, got {len(data)}")


def derive_public(seed: bytes) -> bytes:
    """Raw 32-byte public key derived from a raw 32-byte seed."""
    _assert_length(seed, 32, "ED25519_INVALID_SEED_LENGTH", "ed25519 seed")
    key = Ed25519PrivateKey.from_private_bytes(seed)
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def sign(seed: bytes, message: bytes) -> bytes:
    """Deterministic RFC 8032 signature — 64 bytes, same input always yields
    the same output in every language."""
    _assert_length(seed, 32, "ED25519_INVALID_SEED_LENGTH", "ed25519 seed")
    return Ed25519PrivateKey.from_private_bytes(seed).sign(message)


def verify(pub: bytes, message: bytes, sig: bytes) -> bool:
    """Boolean False on ANY mismatch (tampered message, tampered signature,
    wrong key) — verification failure is an ordinary outcome, never an
    exception. Raises Ed25519InputError only on malformed input lengths."""
    _assert_length(pub, 32, "ED25519_INVALID_PUBLIC_KEY_LENGTH", "ed25519 public key")
    _assert_length(sig, 64, "ED25519_INVALID_SIGNATURE_LENGTH", "ed25519 signature")
    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(sig, message)
        return True
    except InvalidSignature:
        return False


def fingerprint_hex(pub: bytes) -> str:
    """The operator-facing fingerprint: lowercase hex SHA-256 of the raw
    32-byte public key — 64 chars, the string compared at install time."""
    _assert_length(pub, 32, "ED25519_INVALID_PUBLIC_KEY_LENGTH", "ed25519 public key")
    return hashlib.sha256(pub).hexdigest()
