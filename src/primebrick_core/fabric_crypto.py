"""
fabric_crypto.py — Primebrick fabric crypto envelope (python implementation).

Contract: primebrick-v3-fabric-spec `golden/crypto/vectors.json` — the surface
is self-describing in the vector metadata (no prose spec exists yet — honest
gap ledgered in the python plan §13.6):

  algorithm   — AES-256-GCM, iv 12B, tag 16B appended to ciphertext;
                key = HMAC-SHA256(partA, f"{partB}:{generation}")
  wire_format — ext-json {"enc":1,"gen":N,"iv":b64url(12B),"data":b64url(ct||tag)}
  plaintext   — extJsonStringify({"p": payload, "h": headers})

Implemented FROM THE CONTRACT and the divergence chapter
`registry/divergence/crypto-primitives.md` — never transliterated from the
TypeScript fixtures.

Hard contract points encoded here:

- base64url is UNPADDED on the wire (chapter trap: python urlsafe_b64encode
  emits '=' padding — stripped on encode, restored on decode). A one-character
  difference is a byte-level conformance failure.
- Wire shape key order is significant: enc, gen, iv, data — the ext-json
  codec preserves insertion order, so the envelope is BUILT in that order.
- Fail-closed always: tampering, wrong keys and unknown generations raise —
  a message that cannot be authenticated never silently degrades. Error texts
  carry the contractual codes MESSAGE_INTEGRITY_VIOLATION and
  MESSAGE_KEY_GENERATION_UNKNOWN.
- Key resolution is dependency-injected: the caller supplies the resolver
  (production: KMS/Vault-backed; testee: fixture map). The envelope code
  never fetches keys on its own.

Dependency note: `cryptography` is the pre-ratified python crypto dependency
(chapter crypto-primitives.md, pinned 51.0.1 per fixed-versioning doctrine).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from typing import Callable, NamedTuple, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

__all__ = [
    "derive_message_key",
    "seal_envelope",
    "open_envelope",
    "OpenedEnvelope",
    "CryptoError",
    "MESSAGE_INTEGRITY_VIOLATION",
    "MESSAGE_KEY_GENERATION_UNKNOWN",
]

MESSAGE_INTEGRITY_VIOLATION = "MESSAGE_INTEGRITY_VIOLATION"
MESSAGE_KEY_GENERATION_UNKNOWN = "MESSAGE_KEY_GENERATION_UNKNOWN"

_IV_LEN = 12  # bytes — contractual (structural_random_iv.iv_b64url_len=16 unpadded)


class CryptoError(ValueError):
    """Crypto contract failure. str() carries the contractual error code —
    the conformance harness matches it as a substring."""


class OpenedEnvelope(NamedTuple):
    """Result of a successful open: payload + headers, the two members of the
    ext-json plaintext shape {"p", "h"}. Named fields, never positional
    guessing — mirroring the reference contract."""

    payload: object
    headers: object


# ─── base64url unpadded — the encoding seam is contract surface ──────────────

def b64url_encode(data: bytes) -> str:
    """base64url WITHOUT padding — the wire encoding. Python emits '='
    padding by default (chapter-documented trap); it is stripped here,
    never at call sites."""
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64url_decode(text: str) -> bytes:
    """Inverse of b64url_encode — padding restored mechanically."""
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


# ─── key derivation ──────────────────────────────────────────────────────────

def derive_message_key(part_a: str, part_b: str, generation: int) -> bytes:
    """key = HMAC-SHA256(partA, f"{partB}:{generation}") — deterministic per
    generation, 32 bytes. Contract-verbatim construction from the vector
    metadata; conformance-proven against derive/gen-1, gen-2, gen-100."""
    msg = f"{part_b}:{generation}".encode("utf-8")
    return hmac.new(part_a.encode("utf-8"), msg, hashlib.sha256).digest()


# ─── seal ────────────────────────────────────────────────────────────────────

def seal_envelope(key: bytes, generation: int, plaintext: bytes, iv: bytes) -> dict:
    """Encrypt plaintext bytes with AES-256-GCM and return the wire-shaped
    envelope dict — keys inserted in contractual wire order (enc, gen, iv,
    data); the ext-json codec preserves that order byte-exactly.

    cryptography's AESGCM.encrypt returns ciphertext||tag concatenated —
    the exact contract construction, verified empirically (len = pt + 16).
    """
    if len(key) != 32:
        raise CryptoError(f"{MESSAGE_INTEGRITY_VIOLATION}: key must be 32 bytes, got {len(key)}")
    if len(iv) != _IV_LEN:
        raise CryptoError(f"{MESSAGE_INTEGRITY_VIOLATION}: iv must be {_IV_LEN} bytes, got {len(iv)}")
    ct_tag = AESGCM(key).encrypt(iv, plaintext, None)
    return {
        "enc": 1,
        "gen": generation,
        "iv": b64url_encode(iv),
        "data": b64url_encode(ct_tag),
    }


# ─── open ────────────────────────────────────────────────────────────────────

def open_envelope(
    envelope: dict,
    resolve_key: Callable[[int], Optional[bytes]],
) -> OpenedEnvelope:
    """Authenticate and decrypt a wire-shaped envelope. Fail-closed always:

    - generation with no resolvable key → MESSAGE_KEY_GENERATION_UNKNOWN
    - wrong key / tampered ciphertext or tag → MESSAGE_INTEGRITY_VIOLATION
    - malformed envelope shape → MESSAGE_INTEGRITY_VIOLATION (a malformed
      envelope is indistinguishable from a tampered one — never trusted)

    resolve_key is dependency-injected: the caller decides where keys live.
    Returns the parsed plaintext split as OpenedEnvelope(payload, headers);
    plaintext parsing uses the ext-json codec — the caller re-serializes
    with the same codec for byte-exact round-trips.
    """
    if not isinstance(envelope, dict) or envelope.get("enc") != 1:
        raise CryptoError(f"{MESSAGE_INTEGRITY_VIOLATION}: malformed envelope — enc must be 1")
    generation = envelope.get("gen")
    iv_b64 = envelope.get("iv")
    data_b64 = envelope.get("data")
    if not isinstance(generation, int) or isinstance(generation, bool):
        raise CryptoError(f"{MESSAGE_INTEGRITY_VIOLATION}: malformed envelope — gen must be an integer")
    if not isinstance(iv_b64, str) or not isinstance(data_b64, str):
        raise CryptoError(f"{MESSAGE_INTEGRITY_VIOLATION}: malformed envelope — iv/data must be strings")

    key = resolve_key(generation)
    if key is None:
        raise CryptoError(f"{MESSAGE_KEY_GENERATION_UNKNOWN}: no key for generation {generation}")

    try:
        iv = b64url_decode(iv_b64)
        ct_tag = b64url_decode(data_b64)
    except Exception as exc:
        raise CryptoError(f"{MESSAGE_INTEGRITY_VIOLATION}: malformed base64url — {exc}") from exc

    try:
        plaintext = AESGCM(key).decrypt(iv, ct_tag, None)
    except InvalidTag as exc:
        raise CryptoError(MESSAGE_INTEGRITY_VIOLATION) from exc

    # plaintext is ext-json text {"p","h"} — parsing is delegated to the
    # codec, which the caller owns too (cross-surface contract reuse).
    from primebrick_core.ext_json import loads

    body = loads(plaintext.decode("utf-8"))
    if not isinstance(body, dict):
        raise CryptoError(f"{MESSAGE_INTEGRITY_VIOLATION}: plaintext is not an object")
    return OpenedEnvelope(payload=body.get("p"), headers=body.get("h"))
