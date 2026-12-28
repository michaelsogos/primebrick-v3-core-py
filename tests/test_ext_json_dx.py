"""
test_ext_json_dx.py — DX-level unit tests for the ext-json codec.

These are developer-experience tests, NOT conformance proof: conformance is
measured ONLY by the fabric-spec harness against the canonical golden
vectors (45 cases). These tests exist so a python developer can iterate with
fast local feedback. Zero dependencies — stdlib unittest.

Run: python -m unittest discover tests -v   (from the repo root, with
PYTHONPATH=src or an editable install)
"""

import unittest

from primebrick_core.ext_json import dumps, loads, ExtJsonError, RFC7807StatusInt


class TestSerializationDX(unittest.TestCase):
    def test_int_is_bare_arbitrary_precision(self):
        self.assertEqual(dumps({"v": 123456789012345678901234567890}),
                         '{"v":123456789012345678901234567890}')

    def test_negative_huge_int(self):
        self.assertEqual(dumps({"v": -123456789012345678901234567890}),
                         '{"v":-123456789012345678901234567890}')

    def test_integral_float_becomes_integer_token(self):
        self.assertEqual(dumps({"v": 42.0}), '{"v":42}')

    def test_float_stays_float(self):
        self.assertEqual(dumps({"v": 1.5}), '{"v":1.5}')

    def test_key_order_is_insertion_order_never_sorted(self):
        self.assertEqual(dumps({"z": 1, "a": 2, "m": 3}), '{"z":1,"a":2,"m":3}')

    def test_unicode_emitted_raw_never_ascii_escaped(self):
        self.assertEqual(dumps({"v": "città € ✓"}), '{"v":"città € ✓"}')

    def test_control_escapes(self):
        self.assertEqual(dumps({"v": 'a"b\\c\nd\te'}), '{"v":"a\\"b\\\\c\\nd\\te"}')


class TestDeserializationDX(unittest.TestCase):
    def test_integer_materializes_as_int(self):
        self.assertEqual(loads('{"v":42}')["v"], 42)
        self.assertIs(type(loads('{"v":42}')["v"]), int)

    def test_huge_integer_exact(self):
        v = loads('{"v":123456789012345678901234567890}')["v"]
        self.assertEqual(v, 123456789012345678901234567890)

    def test_exponent_integral_becomes_int(self):
        self.assertEqual(loads('{"v":1e3}')["v"], 1000)
        self.assertIs(type(loads('{"v":1e3}')["v"]), int)

    def test_decimal_point_integral_becomes_int(self):
        self.assertEqual(loads('{"v":1.0}')["v"], 1)
        self.assertIs(type(loads('{"v":1.0}')["v"]), int)

    def test_non_integer_stays_float(self):
        self.assertEqual(loads('{"v":1.5}')["v"], 1.5)
        self.assertIs(type(loads('{"v":1.5}')["v"]), float)

    def test_rfc7807_status_is_marked_number_typed(self):
        obj = loads('{"type":"about:blank","title":"T","detail":"D","status":400}')
        self.assertIsInstance(obj["status"], RFC7807StatusInt)
        self.assertEqual(obj["status"], 400)  # behaves as plain int in userland

    def test_status_outside_shape_is_plain_int(self):
        obj = loads('{"status":400}')
        self.assertIs(type(obj["status"]), int)
        self.assertNotIsInstance(obj["status"], RFC7807StatusInt)


class TestStrictRejectionDX(unittest.TestCase):
    def assert_marker(self, wire: str, marker: str):
        with self.assertRaises(ExtJsonError) as ctx:
            loads(wire)
        self.assertIn(marker, str(ctx.exception))

    def test_duplicate_key(self):
        self.assert_marker('{"a":1,"a":2}', 'ext-json: duplicate key "a" @11')

    def test_duplicate_key_nested(self):
        self.assert_marker('{"x":{"a":1,"a":2}}', 'ext-json: duplicate key "a" @16')

    def test_trailing_comma(self):
        self.assert_marker('{"a":1,}', 'ext-json: mismatched closing bracket or trailin')
        self.assert_marker('[1,2,]', 'ext-json: mismatched closing bracket or trailin')

    def test_leading_zero(self):
        self.assert_marker('{"v":01}', 'ext-json: invalid literal 01 @7')

    def test_bare_identifier(self):
        self.assert_marker('{"v":undefined}', 'ext-json: invalid literal undefined @14')

    def test_unterminated_string(self):
        self.assert_marker('{"a":"abc}', 'ext-json: unterminated string @5')

    def test_empty_input(self):
        self.assert_marker('', 'ext-json: unclosed or truncated input @0')

    def test_single_quotes(self):
        self.assert_marker("{'a':1}", 'ext-json: expected key string @1')


class TestRoundTripDX(unittest.TestCase):
    def test_byte_exact_roundtrip(self):
        wire = '{"z":1,"a":[1,2,1.5,"x",null,true],"m":{"deep":123456789012345678901234567890}}'
        self.assertEqual(dumps(loads(wire)), wire)


if __name__ == "__main__":
    unittest.main()
