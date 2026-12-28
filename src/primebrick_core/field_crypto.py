"""
Field ciphertext — the frozen `enc:v1` FLE envelope: grammar + crypto ops.

Mirror of the reference pair — core/field-ciphertext.ts (pure-data grammar)
and dal-pg/crypto/field-seal.ts (seal/open) — merged into one module per the
python placement precedent (fabric_crypto.py: crypto ops live in core-py,
the cryptography library being environment-neutral pure pip).

Contract (feature-field-security-fle piece 7.7, field-security.mdx:70-97):
- format FROZEN: `enc:v1:<subject>:<base64url(iv‖ct‖tag)>` — every ciphertext
  ever written carries this shape; the grammar can never drift.
- AES-256-GCM, 32-byte DEK, random 12-byte iv per seal — the same plaintext
  sealed twice never yields the same ciphertext.
- the subject (the row's uuid) is embedded in the envelope AND bound into
  the GCM additional-authenticated-data: a transplanted ciphertext fails
  authentication even under a hypothetically correct key.
- authentication failure is NEVER a wrong plaintext: opening rejects with
  FieldIntegrityViolationError.
- null is never a seal input (no value → no ciphertext, handled by the
  write path before this layer); empty string is a legitimate sealable
  value.
"""

from __future__ import annotations

import base64
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FIELD_CRYPTO_VERSION = "v1"

IV_BYTES = 12
TAG_BYTES = 16
DEK_BYTES = 32


class FieldCiphertextFormatError(Exception):
    """The input claims the `enc:` shape but violates the format grammar."""


class FieldIntegrityViolationError(Exception):
    """The ciphertext failed GCM authentication — tampered, foreign, opened
    with the wrong key, or transplanted under a different subject. NEVER a
    wrong plaintext: rejection is the contract."""


# The closed grammar. Subject can never contain ':' — uuids satisfy this by
# construction, which is why they are safe subjects. The payload charset is
# base64url; padding is tolerated if present because producers in other
# ecosystems may emit it, and the payload is opaque to this layer anyway.
FORMAT_RE = re.compile(r"^enc:v1:([^:]+):([A-Za-z0-9_-]+=*)$")


def is_field_ciphertext(value: object) -> bool:
    """Type guard — the value is a well-formed v1 field ciphertext."""
    return isinstance(value, str) and FORMAT_RE.match(value) is not None


def parse_field_ciphertext(value: str) -> tuple[str, str]:
    """Parse a ciphertext value into (subject, payload) segments.
    Raises FieldCiphertextFormatError on malformed input."""
    match = FORMAT_RE.match(value)
    if match is None:
        raise FieldCiphertextFormatError("not a v1 field ciphertext")
    return match.group(1), match.group(2)


def build_field_ciphertext(subject: str, payload: str) -> str:
    """Compose the frozen envelope shape from its segments — the inverse of
    parse, for producers that already hold ciphertext bytes."""
    if not subject or ":" in subject:
        raise FieldCiphertextFormatError("subject must be non-empty and never contain ':'")
    return f"enc:{FIELD_CRYPTO_VERSION}:{subject}:{payload}"


def _check_dek(dek: bytes) -> None:
    if len(dek) != DEK_BYTES:
        raise FieldCiphertextFormatError("DEK must be 32 bytes")


def _check_subject(subject: str) -> None:
    if not subject or ":" in subject:
        raise FieldCiphertextFormatError("subject must be non-empty and never contain ':'")


def _b64url_encode(raw: bytes) -> str:
    """base64url without padding — the canonical producer form (node
    base64url emits none; the grammar tolerates it on read only)."""
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    """base64url tolerant of absent padding — the mirror of the reference
    Buffer.from(x, 'base64url') leniency."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def seal_field_value(dek: bytes, subject: str, plaintext: str) -> str:
    """Seal a plaintext field value under the subject's DEK. Random 12-byte
    iv per seal — the same plaintext+key never yields the same ciphertext
    twice. Synchronous single path — never a coroutine, mirroring the
    benchmark-ratified sync binding of the reference."""
    _check_dek(dek)
    _check_subject(subject)
    iv = os.urandom(IV_BYTES)
    # cryptography's AESGCM.encrypt returns ciphertext‖tag concatenated —
    # byte-identical to the reference manual assembly (fabric_crypto.py
    # precedent). The subject is the AAD — binding defense in depth.
    ct_tag = AESGCM(dek).encrypt(iv, plaintext.encode("utf-8"), subject.encode("utf-8"))
    return build_field_ciphertext(subject, _b64url_encode(iv + ct_tag))


def open_field_value(dek: bytes, value: str) -> str:
    """Open a sealed field value. The envelope's own subject segment is
    bound into the GCM AAD — a transplanted or tampered subject
    self-defeats. Authentication failure ALWAYS raises
    FieldIntegrityViolationError."""
    _check_dek(dek)
    subject, payload = parse_field_ciphertext(value)
    raw = _b64url_decode(payload)
    if len(raw) < IV_BYTES + TAG_BYTES:
        raise FieldCiphertextFormatError("payload too short to be authentic")
    iv = raw[:IV_BYTES]
    ct_tag = raw[IV_BYTES:]
    try:
        plaintext = AESGCM(dek).decrypt(iv, ct_tag, subject.encode("utf-8"))
    except (InvalidTag, ValueError) as exc:
        raise FieldIntegrityViolationError("field ciphertext integrity violation") from exc
    return plaintext.decode("utf-8")
