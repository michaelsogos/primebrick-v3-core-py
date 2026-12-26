"""W-SEQNOW.1 — the sequence pattern engine unit contract. The canonical
motor is byte-exact against core/sequence.ts: grammar gate errors, period
scoping, partition identity, rendering semantics. These are the reference
behaviors frozen here so a future edit cannot drift them silently."""

import unittest
from datetime import datetime, timezone

from primebrick_core.sequence import (
    derive_period_key,
    parse_sequence_directive,
    parse_sequence_pattern,
    render_sequence_range,
    render_sequence_value,
    sequence_partition_key,
    validate_sequence_partitions,
)

AT = datetime(2024, 6, 15, 10, 30, 45, tzinfo=timezone.utc)


class TestPatternGrammar(unittest.TestCase):
    def test_valid_pattern_shape(self):
        p = parse_sequence_pattern("ORD-{seq:5}")
        self.assertEqual(p["counter_width"], 5)
        self.assertEqual(p["period_kind"], "none")
        self.assertEqual(p["sez_slots"], [])
        kinds = [s["kind"] for s in p["segments"]]
        self.assertEqual(kinds, ["literal", "counter"])

    def test_period_kind_from_finest_date_token(self):
        self.assertEqual(parse_sequence_pattern("{yyyy}-{seq}")["period_kind"], "year")
        self.assertEqual(parse_sequence_pattern("{yyyy}-{q}-{seq}")["period_kind"], "quarter")
        self.assertEqual(parse_sequence_pattern("{yyyy}-{MM}-{seq}")["period_kind"], "month")
        self.assertEqual(parse_sequence_pattern("{dd}-{MM}-{seq}")["period_kind"], "day")
        # time tokens NEVER scope the period — cosmetic claim-time stamps
        self.assertEqual(parse_sequence_pattern("{yyyy}-{HH}-{seq}")["period_kind"], "year")
        self.assertEqual(parse_sequence_pattern("{mm}-{seq}")["period_kind"], "none")

    def test_sez_slots_in_slot_order(self):
        p = parse_sequence_pattern("{sez3}-{sez}-{seq}")
        self.assertEqual(p["sez_slots"], ["sez", "sez3"])

    def test_brace_escapes(self):
        p = parse_sequence_pattern("{{literal}}-{seq}")
        # the trailing dash belongs to the literal segment — flush happens
        # only when a token opens.
        self.assertEqual(p["segments"][0], {"kind": "literal", "text": "{literal}-"})
        self.assertEqual(render_sequence_value(p, 1, AT), "{literal}-1")

    def test_byte_exact_errors(self):
        cases = [
            ("", "sequence pattern must be a non-empty string"),
            ("ORD-", "sequence pattern: missing the {seq} counter slot"),
            ("{seq}{seq}", "sequence pattern: exactly one {seq} counter slot is allowed"),
            ("{seq", "sequence pattern: unclosed '{' at index 0"),
            ("a}b", "sequence pattern: unmatched '}' at index 1"),
            ("{seq:0}", "sequence pattern: {seq:0} — width must be an integer 1..19"),
            ("{seq:20}", "sequence pattern: {seq:20} — width must be an integer 1..19"),
            ("{seq:abc}", "sequence pattern: {seq:abc} — width must be an integer 1..19"),
            ("{yyyy}{yyyy}{seq}", "sequence pattern: {yyyy} appears twice"),
            ("{sez}{sez}{seq}", "sequence pattern: {sez} appears twice"),
        ]
        for source, message in cases:
            with self.assertRaises(ValueError, msg=source) as ctx:
                parse_sequence_pattern(source)
            self.assertEqual(str(ctx.exception), message, source)

    def test_unknown_token_message_carries_allowed_list(self):
        with self.assertRaises(ValueError) as ctx:
            parse_sequence_pattern("{bad}{seq}")
        self.assertEqual(
            str(ctx.exception),
            "sequence pattern: unknown token {bad} — allowed: {seq[:W]}, "
            "{yyyy}, {yy}, {MM}, {dd}, {q}, {HH}, {hh}, {mm}, {ss}, {sez}, {sez2}, {sez3}",
        )


class TestPartitions(unittest.TestCase):
    def test_partition_key_fixed_tuple(self):
        p = parse_sequence_pattern("{seq}")
        self.assertEqual(sequence_partition_key(p, {}), "\x1f\x1f")
        p2 = parse_sequence_pattern("{sez}-{seq}")
        self.assertEqual(sequence_partition_key(p2, {"sez": "A"}), "A\x1f\x1f")
        p3 = parse_sequence_pattern("{sez3}-{seq}")
        self.assertEqual(sequence_partition_key(p3, {"sez3": "Z"}), "\x1f\x1fZ")

    def test_validate_requires_used_slots(self):
        p = parse_sequence_pattern("{sez}-{seq}")
        with self.assertRaises(ValueError) as ctx:
            validate_sequence_partitions(p, {})
        self.assertIn("requires field 'sez'", str(ctx.exception))

    def test_validate_rejects_surplus_slots(self):
        p = parse_sequence_pattern("{seq}")
        with self.assertRaises(ValueError) as ctx:
            validate_sequence_partitions(p, {"sez": "A"})
        self.assertIn("supplied but the pattern has no {sez} token", str(ctx.exception))


class TestRendering(unittest.TestCase):
    def test_counter_min_width_never_max(self):
        p = parse_sequence_pattern("{seq:5}")
        self.assertEqual(render_sequence_value(p, 1, AT), "00001")
        # overflow renders honestly — uniqueness beats aesthetics
        self.assertEqual(render_sequence_value(p, 100000, AT), "100000")

    def test_negative_sign_outside_padding(self):
        p = parse_sequence_pattern("{seq:4}")
        self.assertEqual(render_sequence_value(p, -5, AT), "-0005")

    def test_no_padding_without_width(self):
        p = parse_sequence_pattern("{seq}")
        self.assertEqual(render_sequence_value(p, 42, AT), "42")

    def test_date_tokens(self):
        p = parse_sequence_pattern("FAT-{yyyy}-{seq:4}")
        self.assertEqual(render_sequence_value(p, 1, AT), "FAT-2024-0001")
        p2 = parse_sequence_pattern("{yy}/{MM}/{dd}-Q{q}-{seq}")
        # q renders bare digit inside the token renderer; the literal Q prefix
        # is authored — check the token forms individually
        r = render_sequence_value(p2, 1, AT)
        self.assertTrue(r.startswith("24/06/15"), r)

    def test_quarter_token(self):
        p = parse_sequence_pattern("{q}-{seq}")
        self.assertEqual(render_sequence_value(p, 1, AT), "Q2-1")

    def test_time_tokens_cosmetic(self):
        p = parse_sequence_pattern("{seq}-{HH}:{mm}:{ss}")
        self.assertEqual(render_sequence_value(p, 7, AT), "7-10:30:45")

    def test_range_steps(self):
        p = parse_sequence_pattern("STP-{seq:4}")
        self.assertEqual(
            render_sequence_range(p, 100, 10, 3, AT),
            ["STP-0100", "STP-0110", "STP-0120"],
        )
        self.assertEqual(render_sequence_range(p, 1, 1, 0, AT), [])

    def test_sez_missing_partition_raises(self):
        p = parse_sequence_pattern("{sez}-{seq}")
        with self.assertRaises(ValueError) as ctx:
            render_sequence_value(p, 1, AT)
        self.assertIn("used but no 'sez' partition supplied", str(ctx.exception))

    def test_tz_resolution(self):
        # 2024-01-01T00:30Z is still 2023 in America/New_York — the IANA zone
        # drives both tokens and period boundary, never ambient wall-clock.
        edge = datetime(2024, 1, 1, 0, 30, tzinfo=timezone.utc)
        p = parse_sequence_pattern("{yyyy}-{seq}")
        self.assertEqual(render_sequence_value(p, 1, edge, tz="UTC"), "2024-1")
        self.assertEqual(render_sequence_value(p, 1, edge, tz="America/New_York"), "2023-1")
        self.assertEqual(derive_period_key("year", edge, "America/New_York"), "2023")

    def test_derive_period_key_shapes(self):
        self.assertEqual(derive_period_key("none", AT, "UTC"), "")
        self.assertEqual(derive_period_key("year", AT, "UTC"), "2024")
        self.assertEqual(derive_period_key("quarter", AT, "UTC"), "2024-Q2")
        self.assertEqual(derive_period_key("month", AT, "UTC"), "2024-06")
        self.assertEqual(derive_period_key("day", AT, "UTC"), "2024-06-15")


class TestDirectiveParsing(unittest.TestCase):
    UUID = "468a72b3-1db0-54b2-b0de-85b392904b3d"

    def test_string_form(self):
        self.assertEqual(parse_sequence_directive({"seq": self.UUID}), {"seq": self.UUID})

    def test_uuid_object_form_with_ctx(self):
        d = parse_sequence_directive({"seq": {"uuid": self.UUID, "at": "2024-06-15T10:00:00.000Z"}})
        self.assertIsNotNone(d)
        self.assertEqual(d["seq"]["uuid"], self.UUID)
        self.assertEqual(d["seq"]["at"], "2024-06-15T10:00:00.000Z")

    def test_expr_form(self):
        d = parse_sequence_directive({"seq": {"pattern": "STP-{seq:4}", "step": 10, "start": 100, "tz": "UTC"}})
        self.assertIsNotNone(d)
        self.assertEqual((d["seq"]["step"], d["seq"]["start"]), (10, 100))

    def test_refusals_return_none(self):
        bad = [
            "raw-literal",
            {"seq": "not-a-uuid"},
            {"seq": {"uuid": "not-a-uuid"}},
            {"seq": {"pattern": "X-{seq}", "step": 0, "start": 1}},
            {"seq": {"pattern": "X-{seq}", "step": 1.5, "start": 1}},
            {"seq": {"pattern": "X-{seq}", "step": True, "start": 1}},
            {"seq": {"pattern": "bad-pattern-no-counter", "step": 1, "start": 1}},
            {"seq": {"pattern": "X-{seq}", "step": 1, "start": 1, "tz": "Not/AZone"}},
            {"seq": {"uuid": self.UUID, "at": "not-a-date"}},
            {"seq": {"uuid": self.UUID}, "extra": 1},
            {"seq": {"pattern": "X-{seq}", "step": 1, "start": 1, "unknown": 1}},
            {"seq": {"pattern": "{sez}-{seq}", "step": 1, "start": 1}},  # missing required sez
        ]
        for raw in bad:
            self.assertIsNone(parse_sequence_directive(raw), raw)


class TestReviveMath(unittest.TestCase):
    """W-SEQNOW.2 — the revive calendar math, byte-mirror of the reference
    cases (core/sequence.ts revive section + sequence-revive.test.ts seeds)."""

    def utc(self, y, mo, d, h=0, mi=0):
        return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)

    # ── interval parsing ─────────────────────────────────────────────────

    def test_parse_revive_interval_closed_format(self):
        from primebrick_core.sequence import parse_revive_interval

        self.assertEqual(parse_revive_interval("1 year"), {"count": 1, "unit": "year"})
        self.assertEqual(parse_revive_interval("15 days"), {"count": 15, "unit": "day"})
        self.assertEqual(parse_revive_interval("2 quarters"), {"count": 2, "unit": "quarter"})
        for bad in ["whenever", "1", "year", "1 years extra", "", "1 centurys"]:
            self.assertIsNone(parse_revive_interval(bad), bad)

    def test_parse_specs_instant_pins(self):
        from primebrick_core.sequence import parse_grace_spec, parse_revive_spec

        pinned = parse_revive_spec("at 2027-06-16T00:00:00Z")
        self.assertEqual(pinned["kind"], "at")
        self.assertEqual(pinned["at"], self.utc(2027, 6, 16))
        # the machine-prefixed sigil form parses identically
        self.assertEqual(parse_revive_spec("@at 2027-06-16T00:00:00Z")["kind"], "at")
        self.assertEqual(parse_grace_spec("until 2027-01-20T00:00:00Z")["kind"], "at")
        self.assertEqual(parse_grace_spec("30 days"), {"kind": "interval", "count": 30, "unit": "day"})
        # bare dates are tz-ambiguous — rejected by the RFC3339 gate
        self.assertIsNone(parse_revive_spec("at 2027-06-16"))

    # ── expire anchoring — calendar boundaries, never rolling ────────────

    def test_expire_at_calendar_anchored(self):
        from primebrick_core.sequence import revive_expire_at

        self.assertEqual(revive_expire_at(self.utc(2026, 3, 15), "1 year", "UTC"), self.utc(2027, 1, 1))
        self.assertEqual(revive_expire_at(self.utc(2026, 3, 15), "1 month", "UTC"), self.utc(2026, 4, 1))
        self.assertEqual(revive_expire_at(self.utc(2026, 3, 15, 15), "1 day", "UTC"), self.utc(2026, 3, 16))
        self.assertEqual(revive_expire_at(self.utc(2026, 3, 15), "15 days", "UTC"), self.utc(2026, 3, 30))
        self.assertEqual(revive_expire_at(self.utc(2026, 5, 15), "1 quarter", "UTC"), self.utc(2026, 7, 1))
        # ISO week starts Monday — Wed Mar-11-2026 rolls back to Mon Mar-9 + 1 week
        self.assertEqual(revive_expire_at(self.utc(2026, 3, 11), "1 week", "UTC"), self.utc(2026, 3, 16))
        # the at-pin lands exactly
        pinned = revive_expire_at(self.utc(2026, 3, 15), "at 2027-06-16T00:00:00Z", "UTC")
        self.assertEqual(pinned, self.utc(2027, 6, 16))

    def test_expire_at_tz_aware_boundary(self):
        from primebrick_core.sequence import revive_expire_at

        # Jan-1 00:00 in Europe/Rome is Dec-31 23:00 UTC — the boundary is
        # wall-calendar in the row's zone, never UTC-midnight.
        exp = revive_expire_at(self.utc(2026, 3, 15), "1 year", "Europe/Rome")
        self.assertEqual(exp, datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc))

    # ── grace arithmetic — wall-clock, DST-safe ──────────────────────────

    def test_add_interval_dst_safe(self):
        from primebrick_core.sequence import revive_add_interval

        # Europe/Rome springs forward 2026-03-29 — '1 day' from Mar-28 23:00 UTC
        # (midnight Mar-29 local) lands on midnight Mar-30 local = 22:00 UTC,
        # never +24h into the wrong offset.
        got = revive_add_interval(self.utc(2026, 3, 28, 23), "1 day", "Europe/Rome")
        self.assertEqual(got, self.utc(2026, 3, 29, 22))

    def test_add_interval_until_pin_passthrough(self):
        from primebrick_core.sequence import revive_add_interval

        self.assertEqual(
            revive_add_interval(self.utc(2027, 1, 1), "until 2027-01-20T00:00:00Z", "UTC"),
            self.utc(2027, 1, 20),
        )

    # ── derive_period_label — parse-and-preserve ─────────────────────────

    def test_label_shapes(self):
        from primebrick_core.sequence import derive_period_label

        cases = [
            ("2026", "1 year", "2027"),
            ("26", "1 year", "27"),
            ("2026-Q1", "1 quarter", "2026-Q2"),
            ("2026-Q4", "1 quarter", "2027-Q1"),
            ("2026-Q2", "1 year", "2027-Q2"),
            ("2026-03", "1 month", "2026-04"),
            ("2026-03", "1 year", "2027-03"),
            ("2026-03-16", "1 day", "2026-03-17"),
            ("2026-W14", "1 week", "2026-W15"),
            ("03", "1 month", "04"),  # bare 2-digit under a month unit is MM
        ]
        for current, every, want in cases:
            self.assertEqual(derive_period_label(current, every), want, f"{current} + {every}")

    def test_label_month_clamp_never_rollover(self):
        from primebrick_core.sequence import derive_period_label

        # 2026-01-31 + '1 month' → 2026-02-28 — honest period arithmetic,
        # never a Mar-3 rollover.
        self.assertEqual(derive_period_label("2026-01-31", "1 month"), "2026-02-28")

    def test_label_construction_errors(self):
        from primebrick_core.sequence import derive_period_label

        # finer-than-shape is a construction error
        with self.assertRaises(ValueError):
            derive_period_label("2026", "1 month")
        # bare-month shape cannot express a year-multiple increment
        with self.assertRaises(ValueError):
            derive_period_label("03", "12 months")
        # unparseable label
        with self.assertRaises(ValueError):
            derive_period_label("alpha", "1 year")
        # invalid interval
        with self.assertRaises(ValueError):
            derive_period_label("2026", "whenever")
        # bare 2-digit under day/week is ambiguous — unparseable
        with self.assertRaises(ValueError):
            derive_period_label("26", "1 week")

    def test_revive_advance_spec(self):
        from primebrick_core.sequence import revive_advance_spec

        self.assertEqual(revive_advance_spec("2 years", "none"), {"count": 2, "unit": "year"})
        # at-pin: the pattern's own grain advances the slot
        self.assertEqual(revive_advance_spec("at 2027-06-16T00:00:00Z", "year"), {"count": 1, "unit": "year"})
        # at-pin on a period-free pattern has no grain — construction error upstream
        self.assertIsNone(revive_advance_spec("at 2027-06-16T00:00:00Z", "none"))
        self.assertIsNone(revive_advance_spec("junk", "year"))


if __name__ == "__main__":
    unittest.main()
