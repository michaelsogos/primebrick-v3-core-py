"""
test_fabric_crypto_dx.py — DX-level unit tests for the fabric crypto envelope.

These are developer-experience tests, NOT conformance proof: conformance is
measured ONLY by the fabric-spec harness against the canonical golden
vectors (16 cases). Zero additional dependencies — stdlib unittest.

Run: python -m unittest discover tests -v   (with PYTHONPATH=src)
"""

import unittest

from primebrick_core.ext_json import dumps, loads
from primebrick_core.fabric_crypto import (
    MESSAGE_INTEGRITY_VIOLATION,
    MESSAGE_KEY_GENERATION_UNKNOWN,
    CryptoError,
    b64url_decode,
    b64url_encode,
    derive_message_key,
    open_envelope,
    seal_envelope,
)

# fixture-fake material — never real keys, mirroring the fabric-spec doctrine
PART_A = "FIXTURE-FAKE-parte-A-attestation-material-000000000000"
PART_B = "FIXTURE-FAKE-parte-B-gen-1"


class TestKeyDerivationDX(unittest.TestCase):
    def test_deterministic_per_generation(self):
        k1 = derive_message_key(PART_A, PART_B, 1)
        self.assertEqual(k1, derive_message_key(PART_A, PART_B, 1))
        self.assertEqual(len(k1), 32)

    def test_generation_changes_key(self):
        self.assertNotEqual(derive_message_key(PART_A, PART_B, 1), derive_message_key(PART_A, PART_B, 2))

    def test_golden_vector_gen1(self):
        # the canonical contract vector — if this drifts the harness fails too,
        # but the DX feedback loop is faster than the harness round-trip
        self.assertEqual(
            derive_message_key(PART_A, PART_B, 1).hex(),
            "ff3b1715c5542590afdf435cd38aa09a5227dc476b655807e52753fa30033885",
        )


class TestBase64UrlDX(unittest.TestCase):
    def test_unpadded_roundtrip(self):
        for n in (1, 2, 3, 12, 32, 100):
            data = bytes(range(n))
            enc = b64url_encode(data)
            self.assertNotIn("=", enc, "padding must never appear on the wire encoding")
            self.assertEqual(b64url_decode(enc), data)

    def test_iv_12_bytes_is_16_chars(self):
        # structural contract: iv_b64url_len = 16
        self.assertEqual(len(b64url_encode(bytes(12))), 16)


class TestSealOpenDX(unittest.TestCase):
    def setUp(self):
        self.key = derive_message_key(PART_A, PART_B, 1)
        self.iv = bytes(range(12))

    def test_wire_shape_and_key_order(self):
        env = seal_envelope(self.key, 1, b'{"p":null,"h":{}}', self.iv)
        self.assertEqual(list(env.keys()), ["enc", "gen", "iv", "data"], "wire key order is contractual")
        self.assertEqual(env["enc"], 1)
        self.assertEqual(env["gen"], 1)
        self.assertEqual(len(env["iv"]), 16)
        # serialization through the ext-json codec matches the golden shape
        wire = dumps(env)
        self.assertTrue(wire.startswith('{"enc":1,"gen":1,"iv":"AAECAwQFBgcICQoL","data":"'))

    def test_roundtrip(self):
        plaintext = '{"p":{"op":"ping","n":42},"h":{}}'.encode("utf-8")
        env = seal_envelope(self.key, 1, plaintext, self.iv)
        opened = open_envelope(env, lambda gen: self.key if gen == 1 else None)
        self.assertEqual(opened.payload, {"op": "ping", "n": 42})
        self.assertEqual(opened.headers, {})
        # byte-exact re-serialization — the round-trip contract
        self.assertEqual(dumps({"p": opened.payload, "h": opened.headers}), plaintext.decode())

    def test_tampered_ciphertext_rejected(self):
        env = seal_envelope(self.key, 1, b'{"p":null,"h":{}}', self.iv)
        raw = bytearray(b64url_decode(env["data"]))
        raw[0] ^= 0xFF  # flip one bit in the ciphertext
        env["data"] = b64url_encode(bytes(raw))
        with self.assertRaises(CryptoError) as ctx:
            open_envelope(env, lambda gen: self.key)
        self.assertIn(MESSAGE_INTEGRITY_VIOLATION, str(ctx.exception))

    def test_wrong_key_rejected(self):
        env = seal_envelope(self.key, 1, b'{"p":null,"h":{}}', self.iv)
        wrong = derive_message_key(PART_A, PART_B, 2)
        with self.assertRaises(CryptoError) as ctx:
            open_envelope(env, lambda gen: wrong)
        self.assertIn(MESSAGE_INTEGRITY_VIOLATION, str(ctx.exception))

    def test_unknown_generation_rejected(self):
        env = seal_envelope(self.key, 1, b'{"p":null,"h":{}}', self.iv)
        with self.assertRaises(CryptoError) as ctx:
            open_envelope(env, lambda gen: None)
        self.assertIn(MESSAGE_KEY_GENERATION_UNKNOWN, str(ctx.exception))

    def test_unicode_payload_roundtrip(self):
        plaintext = dumps({"p": {"msg": "città € ✓"}, "h": {}}).encode("utf-8")
        env = seal_envelope(self.key, 1, plaintext, self.iv)
        opened = open_envelope(env, lambda gen: self.key)
        self.assertEqual(opened.payload["msg"], "città € ✓")


if __name__ == "__main__":
    unittest.main()
