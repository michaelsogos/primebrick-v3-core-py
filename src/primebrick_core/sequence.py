"""Sequence pattern engine — the python mirror of core/sequence.ts, the ONE
generator shared by ad-hoc (runtime) and persisted (counter-in-DB) sequences.
String interpolation NEVER happens in SQL: the database only escrows integer
counters; this module turns {pattern, counter, step} into rendered codes,
identically for every consumer (same function → no drift).

Grammar (closed) — byte-mirror of the reference:

  segment   := literal | counter | dateToken | timeToken | partition
  counter   := "{seq}" | "{seq:" width "}"     — exactly ONE per pattern
  dateToken := "{yyyy}" | "{yy}" | "{MM}" | "{dd}" | "{q}"
  timeToken := "{HH}" | "{hh}" | "{mm}" | "{ss}" — at most once each
  partition := "{sez}" | "{sez2}" | "{sez3}"   — up to 3, any position
  literal   := any chars except unescaped braces; "{{"→"{", "}}"→"}"

Invariants mirrored verbatim: exactly one counter slot; width is a MIN-width
zero-pad never a max; date tokens scope the counter period by the finest
token; time tokens are cosmetic never scoping; case IS the grammar; the two
period axes are orthogonal; step is non-zero signed; counters are bigint end
to end (python int is arbitrary-precision — the natural mirror).
"""

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

DATE_TOKENS = {"yyyy", "yy", "MM", "dd", "q"}
TIME_TOKENS = {"HH", "hh", "mm", "ss"}
SEZ_TOKENS = {"sez", "sez2", "sez3"}

SEZ_SLOT_ORDER = ("sez", "sez2", "sez3")

DEFAULT_COUNTER_WIDTH = 0
# bigint capacity — PG bigint is signed 64-bit, 19 digits.
MAX_COUNTER_WIDTH = 19

# Finest period each date token implies — yyyy/yy share year.
TOKEN_PERIOD = {
    "yyyy": "year",
    "yy": "year",
    "q": "quarter",
    "MM": "month",
    "dd": "day",
}

PERIOD_ORDER = ["none", "year", "quarter", "month", "day"]

# Sezionale value charset — alphanumerics and separators; the join separator
# (US \x1f) can never appear inside a value.
SEZ_VALUE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-/]*$")
SEZ_JOIN = "\x1f"

# UUID (any version) — matches zod/JSON-Schema format:"uuid".
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _js_number(text):
    """Mirror of JS Number(str) for the {seq:W} width parse: whitespace
    trimmed, empty → 0, decimal and scientific notation accepted, garbage →
    NaN (None here). Returns a float; integer-ness is the caller's check."""
    stripped = text.strip()
    if stripped == "":
        return 0.0
    if not re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", stripped):
        return None
    try:
        return float(stripped)
    except ValueError:
        return None


def parse_sequence_pattern(source):
    """Mirror of parseSequencePattern — the construction gate: anything
    outside the closed grammar raises ValueError with the byte-exact
    reference message, so an invalid pattern can never be persisted on a
    sequence row nor accepted on the wire."""
    if not isinstance(source, str) or len(source) == 0:
        raise ValueError("sequence pattern must be a non-empty string")
    segments = []
    seen_dates = set()
    seen_times = set()
    seen_sez = set()
    counter_width = DEFAULT_COUNTER_WIDTH
    counters = 0
    literal = ""

    def flush():
        nonlocal literal
        if len(literal) > 0:
            segments.append({"kind": "literal", "text": literal})
            literal = ""

    i = 0
    while i < len(source):
        ch = source[i]
        if ch == "{":
            if i + 1 < len(source) and source[i + 1] == "{":
                literal += "{"
                i += 2
                continue
            end = source.find("}", i + 1)
            if end == -1:
                raise ValueError(f"sequence pattern: unclosed '{{' at index {i}")
            flush()
            token = source[i + 1 : end]
            if token == "seq" or token.startswith("seq:"):
                counters += 1
                if token != "seq":
                    w_raw = token[4:]
                    num = _js_number(w_raw)
                    w = int(num) if num is not None and num == int(num) else 0
                    if num is None or num != int(num) or w < 1 or w > MAX_COUNTER_WIDTH:
                        raise ValueError(
                            f"sequence pattern: {{seq:{w_raw}}} — width must be an integer 1..{MAX_COUNTER_WIDTH}"
                        )
                    counter_width = w
                segments.append({"kind": "counter", "width": counter_width})
            elif token in SEZ_TOKENS:
                if token in seen_sez:
                    raise ValueError(f"sequence pattern: {{{token}}} appears twice")
                seen_sez.add(token)
                segments.append({"kind": "sez", "slot": token})
            elif token in DATE_TOKENS:
                if token in seen_dates:
                    raise ValueError(f"sequence pattern: {{{token}}} appears twice")
                seen_dates.add(token)
                segments.append({"kind": "date", "token": token})
            elif token in TIME_TOKENS:
                if token in seen_times:
                    raise ValueError(f"sequence pattern: {{{token}}} appears twice")
                seen_times.add(token)
                segments.append({"kind": "time", "token": token})
            else:
                raise ValueError(
                    f"sequence pattern: unknown token {{{token}}} — allowed: {{seq[:W]}}, "
                    "{yyyy}, {yy}, {MM}, {dd}, {q}, {HH}, {hh}, {mm}, {ss}, {sez}, {sez2}, {sez3}"
                )
            i = end + 1
            continue
        if ch == "}":
            if i + 1 < len(source) and source[i + 1] == "}":
                literal += "}"
                i += 2
                continue
            raise ValueError(f"sequence pattern: unmatched '}}' at index {i}")
        literal += ch
        i += 1
    flush()

    if counters == 0:
        raise ValueError("sequence pattern: missing the {seq} counter slot")
    if counters > 1:
        raise ValueError("sequence pattern: exactly one {seq} counter slot is allowed")

    period_kind = "none"
    for t in seen_dates:
        p = TOKEN_PERIOD[t]
        if PERIOD_ORDER.index(p) > PERIOD_ORDER.index(period_kind):
            period_kind = p
    sez_slots = [s for s in SEZ_SLOT_ORDER if s in seen_sez]
    return {
        "source": source,
        "segments": segments,
        "counter_width": counter_width,
        "period_kind": period_kind,
        "sez_slots": sez_slots,
    }


def validate_sequence_partitions(pattern, partitions):
    """Mirror of validateSequencePartitions — every used token requires its
    field; unused slots must NOT be supplied (a sez the pattern ignores
    would silently mis-key the counter)."""
    parts = partitions or {}
    for slot in pattern["sez_slots"]:
        v = parts.get(slot)
        if not isinstance(v, str) or not SEZ_VALUE_RE.match(v):
            raise ValueError(
                f"sequence partitions: {{{slot}}} requires field '{slot}' — non-empty, charset [A-Za-z0-9_./-]"
            )
    for k in parts:
        if k not in SEZ_TOKENS:
            raise ValueError(f"sequence partitions: unknown slot '{k}'")
        if k not in pattern["sez_slots"]:
            raise ValueError(f"sequence partitions: '{k}' supplied but the pattern has no {{{k}}} token")
    return parts


def sequence_partition_key(pattern, partitions):
    """Mirror of sequencePartitionKey — the FIXED 3-slot tuple joined with
    US (\\x1f): unused slots empty, so a {sez3}-only pattern can never
    collide with a {sez}-only one — the slot position IS the identity."""
    return SEZ_JOIN.join(str(partitions.get(s) or "") for s in SEZ_SLOT_ORDER)


def _date_parts(at, tz=None):
    """Date parts of `at` resolved in `tz` (IANA id; UTC default) — mirror of
    the Intl en-CA/h23 formatToParts decomposition. `at` is a datetime; naive
    values are read as UTC (never ambient wall-clock)."""
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    zoned = at.astimezone(ZoneInfo(tz) if tz else timezone.utc)
    h24 = zoned.hour
    h12 = h24 % 12
    if h12 == 0:
        h12 = 12
    return {
        "yyyy": zoned.year,
        "yy": zoned.year % 100,
        "MM": zoned.month,
        "dd": zoned.day,
        "q": (zoned.month + 2) // 3,
        "HH": h24,
        "hh": h12,
        "mm": zoned.minute,
        "ss": zoned.second,
    }


def _pad2(n):
    return str(n).zfill(2)


def _render_date_token(token, p):
    if token == "yyyy":
        return str(p["yyyy"])
    if token == "yy":
        return _pad2(p["yy"])
    if token == "MM":
        return _pad2(p["MM"])
    if token == "dd":
        return _pad2(p["dd"])
    return f"Q{p['q']}"


def _render_time_token(token, p):
    if token == "HH":
        return _pad2(p["HH"])
    if token == "hh":
        return _pad2(p["hh"])
    if token == "mm":
        return _pad2(p["mm"])
    return _pad2(p["ss"])


def _render_counter(width, counter):
    """MIN-width zero-pad, never a max — a counter overflowing its width
    renders honestly: uniqueness beats aesthetics, always. The negative
    sign sits outside the padding (mirror of renderCounter)."""
    neg = counter < 0
    digits = str(-counter if neg else counter).zfill(width) if width > 0 else str(-counter if neg else counter)
    return f"-{digits}" if neg else digits


def derive_period_key(kind, at, tz=None):
    """Mirror of derivePeriodKey — the counter-identity key for period_kind
    at the business date `at`; '' for period-free patterns."""
    if kind == "none":
        return ""
    p = _date_parts(at, tz)
    if kind == "year":
        return str(p["yyyy"])
    if kind == "quarter":
        return f"{p['yyyy']}-Q{p['q']}"
    if kind == "month":
        return f"{p['yyyy']}-{_pad2(p['MM'])}"
    if kind == "day":
        return f"{p['yyyy']}-{_pad2(p['MM'])}-{_pad2(p['dd'])}"
    raise ValueError(f"derive_period_key: unknown period kind {kind!r}")


def render_sequence_value(pattern, counter, at, tz=None, partitions=None):
    """Mirror of renderSequenceValue — interpolate ONE code. `at` is the
    business date (never ambient); partitions carry the sezionale slots."""
    parts = (
        _date_parts(at, tz)
        if any(s["kind"] in ("date", "time") for s in pattern["segments"])
        else None
    )
    out = ""
    for seg in pattern["segments"]:
        kind = seg["kind"]
        if kind == "literal":
            out += seg["text"]
        elif kind == "counter":
            out += _render_counter(seg["width"], counter)
        elif kind == "time":
            out += _render_time_token(seg["token"], parts)
        elif kind == "sez":
            v = (partitions or {}).get(seg["slot"])
            if v is None:
                raise ValueError(
                    f"sequence render: {{{seg['slot']}}} used but no '{seg['slot']}' partition supplied"
                )
            out += v
        else:
            out += _render_date_token(seg["token"], parts)
    return out


def render_sequence_range(pattern, first, step, count, at, tz=None, partitions=None):
    """Mirror of renderSequenceRange — codes[i] = render(first + i*step).
    THE shared function: forecast display and in-transaction assignment use
    the same code path. count == 0 → []."""
    codes = []
    for i in range(count):
        codes.append(render_sequence_value(pattern, first + i * step, at, tz=tz, partitions=partitions))
    return codes


def valid_iana_tz(tz):
    """Mirror of the Intl.DateTimeFormat(timeZone:) construction probe —
    invalid IANA zones raise at declaration/parse time, never at render."""
    try:
        ZoneInfo(tz)
        return True
    except Exception:
        return False


def _parse_at(value):
    """Parse the directive business date — ISO 8601 wire form. Returns a
    tz-aware datetime or None when unparseable (mirror of the invalid-Date
    rejection in parseSequenceDirective)."""
    try:
        text = value
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def parse_sequence_directive(raw):
    """Mirror of parseSequenceDirective (field-validation.ts:269) — the ONLY
    accepted wire shape for a sequence-bound column. Returns the parsed
    directive or None (shape/decl violation — the caller emits the typed
    refusal). A literal value is never writable: the write path resolves the
    directive in-transaction. Three forms:

      {"seq": "<uuid>"}                        select by uuid
      {"seq": {"uuid": "…", …ctx}}             explicit object form
      {"seq": {"pattern","step","start",…}}    on-the-fly definition

    ctx keys sez/sez2/sez3/at ride both object forms. python int is the
    natural bigint mirror — bools are rejected (never ints)."""
    if not isinstance(raw, dict) or isinstance(raw, list):
        return None
    keys = list(raw.keys())
    if len(keys) != 1 or keys[0] != "seq":
        return None
    seq = raw["seq"]
    if isinstance(seq, str):
        return {"seq": seq} if UUID_RE.match(seq) else None
    if not isinstance(seq, dict) or isinstance(seq, list):
        return None
    skeys = list(seq.keys())
    CTX = ("sez", "sez2", "sez3", "at")
    ctx = {}
    for k in CTX:
        if k not in seq:
            continue
        v = seq[k]
        if not isinstance(v, str) or len(v) == 0:
            return None
        ctx[k] = v
    if "at" in ctx and _parse_at(ctx["at"]) is None:
        return None
    base = {k for k in skeys if k not in CTX}
    # {"uuid": "…"} — select an existing sequence (uuid is the ONLY identity).
    if base == {"uuid"} and isinstance(seq.get("uuid"), str) and UUID_RE.match(seq["uuid"]):
        return {"seq": {"uuid": seq["uuid"], **ctx}}
    # {"pattern","step","start","tz"?} — on-the-fly definition, closed key set.
    if not all(k in ("pattern", "step", "start", "tz") for k in base):
        return None
    if not isinstance(seq.get("pattern"), str) or len(seq["pattern"]) == 0:
        return None
    try:
        parsed = parse_sequence_pattern(seq["pattern"])
    except ValueError:
        return None
    step = seq.get("step")
    if not isinstance(step, int) or isinstance(step, bool) or step == 0:
        return None
    start = seq.get("start")
    if not isinstance(start, int) or isinstance(start, bool):
        return None
    if "tz" in seq and seq["tz"] is not None:
        if not isinstance(seq["tz"], str):
            return None
        if not valid_iana_tz(seq["tz"]):
            return None
    # Sez slots must match the pattern exactly — a missing slot or a surplus
    # key mis-keys the counter silently.
    slots = {k: ctx[k] for k in ("sez", "sez2", "sez3") if k in ctx}
    try:
        validate_sequence_partitions(parsed, slots)
    except ValueError:
        return None
    decl = {
        "pattern": seq["pattern"],
        "step": step,
        "start": start,
    }
    if "tz" in seq:
        decl["tz"] = seq["tz"]
    return {"seq": {**decl, **ctx}}


# ---------------------------------------------------------------------------
# Revive — row-owned period labels (mirror of core/sequence.ts:318-680)
#
# `revive_every`/`revive_grace` travel as 'N unit' text (closed vocabulary).
# A reviving row carries its period in a sez slot (`revive_slot`); the sweep
# advances that slot's label with derive_period_label — parse-and-preserve,
# never a declared format. Instant literals: 'at <RFC3339>' pins expire_at,
# 'until <RFC3339>' pins switch_at; the literal NEVER propagates to a
# successor — the clone sanitizes it to NULL, so an arbitrary date fires
# exactly once and the successor lives as the permanent final generation.
# The canonical emission is machine-prefixed (`@at`/`@until`); the bare
# forms stay valid on READ — rows authored before the sigil parse unchanged.
# ---------------------------------------------------------------------------

SEQUENCE_REVIVE_UNITS = ("day", "week", "month", "quarter", "year")

# '15 days', '1 month', '2 years' — the closed wire format.
REVIVE_INTERVAL_RE = re.compile(r"^(\d+) (day|week|month|quarter|year)s?$")

REVIVE_AT_RE = re.compile(r"^@?at (.+)$")
REVIVE_UNTIL_RE = re.compile(r"^@?until (.+)$")

# Literal instants are absolute — full RFC3339 with an explicit offset
# (Z or ±hh:mm); a bare date would be tz-ambiguous.
RFC3339_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,3})?)?(Z|[+-]\d{2}:\d{2})$")


def parse_revive_interval(text):
    """Parse a 'N unit' revive interval — None on anything outside the
    closed format (validators turn None into the construction error)."""
    m = REVIVE_INTERVAL_RE.match(text) if isinstance(text, str) else None
    if not m:
        return None
    return {"count": int(m.group(1)), "unit": m.group(2)}


def _parse_instant_literal(text, keyword_re):
    m = keyword_re.match(text) if isinstance(text, str) else None
    if not m or not RFC3339_RE.match(m.group(1)):
        return None
    try:
        dt = datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt


def parse_revive_spec(text):
    """`revive_every` spec — 'N unit' cadence or 'at <RFC3339>' pin.
    Returns {"kind":"interval","count","unit"} or {"kind":"at","at"} or None."""
    iv = parse_revive_interval(text)
    if iv:
        return {"kind": "interval", **iv}
    at = _parse_instant_literal(text, REVIVE_AT_RE)
    return {"kind": "at", "at": at} if at else None


def parse_grace_spec(text):
    """`revive_grace` spec — 'N unit' offset or 'until <RFC3339>' pin."""
    iv = parse_revive_interval(text)
    if iv:
        return {"kind": "interval", **iv}
    at = _parse_instant_literal(text, REVIVE_UNTIL_RE)
    return {"kind": "at", "at": at} if at else None


def revive_advance_spec(every, period_kind):
    """The interval a successor's sez label advances by — the authored
    interval itself, or '1 <period_kind>' under an 'at' pin (the pattern's
    own grain is the natural advance — '26'→'27' under a yearly pattern).
    None when the spec is unparseable or 'at' meets a period-free pattern
    (no grain to advance)."""
    spec = parse_revive_spec(every)
    if not spec:
        return None
    if spec["kind"] == "interval":
        return {"count": spec["count"], "unit": spec["unit"]}
    if period_kind == "none":
        return None
    return {"count": 1, "unit": period_kind}


def _wall_to_instant(y, mo, d, h, mi, s, tz):
    """Wall-clock → instant for a tz — iterative offset correction
    (converges in ≤3 passes; revive boundaries are local midnights, which
    always exist on the wall clock). Mirror of wallToInstant."""
    guess = datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc)
    target = datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc)
    for _ in range(4):
        q = _date_parts(guess, tz)
        wall = datetime(q["yyyy"], q["MM"], q["dd"], q["HH"], q["mm"], q["ss"], tzinfo=timezone.utc)
        diff = (target - wall).total_seconds()
        if diff == 0:
            break
        guess = guess + (target - wall)
    return guess


def _days_in_month(y, m):
    if m == 12:
        nxt = datetime(y + 1, 1, 1, tzinfo=timezone.utc)
    else:
        nxt = datetime(y, m + 1, 1, tzinfo=timezone.utc)
    cur = datetime(y, m, 1, tzinfo=timezone.utc)
    return (nxt - cur).days


def _js_add_months_rollover(y, m, d, h, mi, s, months):
    """JS Date#setUTCMonth semantics — the day-of-month is kept and overflow
    ROLLS FORWARD into the following month (Jan 31 + 1mo → Mar 2/3), never
    clamped. Distinct from derivePeriodLabel's deliberate clamp."""
    total = (y * 12 + (m - 1)) + months
    ty = total // 12
    tm = (total % 12) + 1
    while True:
        dim = _days_in_month(ty, tm)
        if d <= dim:
            break
        d -= dim
        tm += 1
        if tm > 12:
            tm = 1
            ty += 1
    return ty, tm, d, h, mi, s


def revive_add_interval(at, interval, tz=None):
    """Add a 'N unit' interval to `at` on the WALL calendar of `tz` (grace
    arithmetic — DST-safe, the wall clock owns the semantics; '1 day' after
    a DST-jump boundary still lands on the next local midnight, not +24h
    into the wrong offset). `at` is an instant; the interval walks its
    zoned wall time forward, then converts back. Mirror of reviveAddInterval."""
    spec = parse_grace_spec(interval)
    if not spec:
        raise ValueError(f'revive interval: invalid format "{interval}"')
    if spec["kind"] == "at":
        return spec["at"]
    iv = spec
    zone = tz or "UTC"
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    p = _date_parts(at, zone)
    y, mo, d = p["yyyy"], p["MM"], p["dd"]
    h, mi, s = p["HH"], p["mm"], p["ss"]
    if iv["unit"] == "day":
        base = datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc) + timedelta(days=iv["count"])
        y, mo, d, h, mi, s = base.year, base.month, base.day, base.hour, base.minute, base.second
    elif iv["unit"] == "week":
        base = datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc) + timedelta(days=7 * iv["count"])
        y, mo, d, h, mi, s = base.year, base.month, base.day, base.hour, base.minute, base.second
    elif iv["unit"] == "month":
        y, mo, d, h, mi, s = _js_add_months_rollover(y, mo, d, h, mi, s, iv["count"])
    elif iv["unit"] == "quarter":
        y, mo, d, h, mi, s = _js_add_months_rollover(y, mo, d, h, mi, s, 3 * iv["count"])
    elif iv["unit"] == "year":
        y, mo, d, h, mi, s = _js_add_months_rollover(y, mo, d, h, mi, s, 12 * iv["count"])
    return _wall_to_instant(y, mo, d, h, mi, s, zone)


def revive_expire_at(at, every, tz=None):
    """The calendar-anchored expiry instant for a reviving row — the first
    period boundary strictly after `at` in the row's timezone: start of the
    current period (midnight today / ISO-week Monday / 1st-of-month /
    quarter start / Jan-1) + count units. '15 days' is day-aligned rolling
    from today's local midnight; '1 year' created Mar-15-2026 expires
    Jan-1-2027 00:00 local. This is the successor's default_from — the
    at-axis boundary. Mirror of reviveExpireAt."""
    spec = parse_revive_spec(every)
    if not spec:
        raise ValueError(f'revive_every: invalid format "{every}"')
    if spec["kind"] == "at":
        return spec["at"]
    iv = spec
    zone = tz or "UTC"
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    p = _date_parts(at, zone)
    y, mo, d = p["yyyy"], p["MM"], p["dd"]
    # start of the current period on the wall calendar.
    if iv["unit"] == "week":
        # ISO week starts Monday — python weekday() is already Monday=0.
        dow = datetime(y, mo, d, tzinfo=timezone.utc).weekday()
        start = datetime(y, mo, d, tzinfo=timezone.utc) - timedelta(days=dow)
    elif iv["unit"] == "month":
        start = datetime(y, mo, 1, tzinfo=timezone.utc)
    elif iv["unit"] == "quarter":
        start = datetime(y, ((mo - 1) // 3) * 3 + 1, 1, tzinfo=timezone.utc)
    elif iv["unit"] == "year":
        start = datetime(y, 1, 1, tzinfo=timezone.utc)
    else:  # day — midnight today
        start = datetime(y, mo, d, tzinfo=timezone.utc)
    # advance count units — same arithmetic family as reviveAddInterval.
    if iv["unit"] == "day":
        start = start + timedelta(days=iv["count"])
    elif iv["unit"] == "week":
        start = start + timedelta(days=7 * iv["count"])
    elif iv["unit"] == "month":
        sy, smo, sd, _, _, _ = _js_add_months_rollover(start.year, start.month, start.day, 0, 0, 0, iv["count"])
        start = datetime(sy, smo, sd, tzinfo=timezone.utc)
    elif iv["unit"] == "quarter":
        sy, smo, sd, _, _, _ = _js_add_months_rollover(start.year, start.month, start.day, 0, 0, 0, 3 * iv["count"])
        start = datetime(sy, smo, sd, tzinfo=timezone.utc)
    elif iv["unit"] == "year":
        sy, smo, sd, _, _, _ = _js_add_months_rollover(start.year, start.month, start.day, 0, 0, 0, 12 * iv["count"])
        start = datetime(sy, smo, sd, tzinfo=timezone.utc)
    return _wall_to_instant(start.year, start.month, start.day, 0, 0, 0, zone)


# Granularity order for the compatibility rule — an increment unit may be
# coarser than the label's shape, never finer ('1 year' advances
# 2026-03 → 2027-03; '1 month' cannot render on 2026).
_UNIT_GRAIN = {"day": 0, "week": 1, "month": 2, "quarter": 3, "year": 4}

_LABEL_SHAPES = [
    (re.compile(r"^\d{4}-Q[1-4]$"), "YYYY-Q", 3),
    (re.compile(r"^\d{4}-W(0[1-9]|[1-4]\d|5[0-3])$"), "YYYY-Www", 1),
    (re.compile(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$"), "YYYY-MM-DD", 0),
    (re.compile(r"^\d{4}-(0[1-9]|1[0-2])$"), "YYYY-MM", 2),
    (re.compile(r"^\d{4}$"), "YYYY", 4),
    # bare 2-digit: YY or MM — the unit disambiguates.
    (re.compile(r"^\d{2}$"), "YY", 4),
]


def _iso_week_parts(dt):
    """ISO-8601 week number + week-year of a UTC date (Thursday rule)."""
    thu = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
    # Thursday of the containing ISO week — weekday() Monday=0.
    thu = thu + timedelta(days=(3 - thu.weekday()))
    wy = thu.year
    jan1 = datetime(wy, 1, 1, tzinfo=timezone.utc)
    wn = int((thu - jan1).total_seconds() // 86400 // 7) + 1
    return {"wy": wy, "wn": wn}


def derive_period_label(current, every):
    """Advance a row-owned period label by one revive_every interval —
    parse-and-preserve: the CURRENT value's shape decides the render, never
    a declared format. 2026→2027, 26→27, 2026-Q1→2026-Q2 (or 2027-Q1 by
    year unit), 2026-03→2026-04, 2026-W14→2026-W15, 2026-03-16→2026-03-17.

    Compatibility rule: the unit must not be FINER than the label's
    granularity — '1 month' on 2026 cannot render (raise); '1 year' on
    2026-03 renders 2027-03. A bare 2-digit label is YY under a year unit,
    MM under a month unit — anything else is a construction error. Raises
    on unparseable values: create-time validation calls this same function
    so a reviving row can never be built with an un-incrementable slot.
    Mirror of derivePeriodLabel."""
    interval = parse_revive_interval(every)
    if not interval:
        raise ValueError(
            f'derivePeriodLabel: invalid revive interval "{every}" — expected \'N (day|week|month|quarter|year)[s]\''
        )
    count, unit = interval["count"], interval["unit"]

    shape = None
    for rex, shp, grain in _LABEL_SHAPES:
        if rex.match(current):
            shape = {"shape": shp, "grain": grain}
            break
    # Bare 2-digit is ambiguous — the unit disambiguates it: '26' under a
    # year unit is YY; under a month/quarter unit it must also be a valid
    # month (01–12), anything else is unparseable.
    if shape and shape["shape"] == "YY":
        n = int(current)
        if unit in ("month", "quarter") and 1 <= n <= 12:
            shape = {"shape": "MM", "grain": 2}
        elif unit != "year":
            shape = None
    if not shape:
        raise ValueError(f'derivePeriodLabel: unparseable period label "{current}" for \'{every}\'')
    if _UNIT_GRAIN[unit] < shape["grain"]:
        raise ValueError(
            f'derivePeriodLabel: \'{every}\' is finer than the label shape of "{current}" — cannot render'
        )

    # Month-delta per unit — day/week advance on the UTC instant instead
    # (only reachable on day/week-grained shapes). add_months CLAMPS the
    # day to the target month's last day — 2026-01-31 + '1 month' →
    # 2026-02-28, honest period arithmetic, never a Mar-3 rollover.
    MONTH_DELTA = {"day": 0, "week": 0, "month": count, "quarter": 3 * count, "year": 12 * count}

    def add_months(y0, m0, d0):
        total = y0 * 12 + (m0 - 1) + MONTH_DELTA[unit]
        y = total // 12
        m = (total % 12) + 1
        last = _days_in_month(y, m)
        return datetime(y, m, min(d0, last), tzinfo=timezone.utc)

    shp = shape["shape"]
    if shp == "YYYY":
        return str(int(current) + count)
    if shp == "YY":
        return _pad2((int(current) + count) % 100)
    if shp == "MM":
        # The label carries no year — a year-multiple increment renders
        # the SAME month value (an un-advancing successor is invalid).
        if MONTH_DELTA[unit] % 12 == 0:
            raise ValueError(
                f'derivePeriodLabel: \'{every}\' does not advance the label "{current}" — bare month shape cannot express it'
            )
        return _pad2(((int(current) - 1 + MONTH_DELTA[unit]) % 12) + 1)
    if shp == "YYYY-MM":
        y, m = (int(x) for x in current.split("-"))
        nxt = add_months(y, m, 1)
        return f"{nxt.year}-{_pad2(nxt.month)}"
    if shp == "YYYY-Q":
        y = int(current[:4])
        q = int(current[6])
        nxt = add_months(y, (q - 1) * 3 + 1, 1)
        return f"{nxt.year}-Q{(nxt.month + 2) // 3}"
    if shp == "YYYY-MM-DD":
        y, m, d = (int(x) for x in current.split("-"))
        if unit in ("day", "week"):
            nxt = datetime(y, m, d, tzinfo=timezone.utc) + timedelta(days=(count if unit == "day" else 7 * count))
        else:
            nxt = add_months(y, m, d)
        return f"{nxt.year}-{_pad2(nxt.month)}-{_pad2(nxt.day)}"
    if shp == "YYYY-Www":
        wy = int(current[:4])
        wn = int(current[6:])
        # Anchor on the week's Monday, add the interval as a UTC delta,
        # recompute the ISO week — week units stay week-true, coarser
        # units land on the same weekday.
        jan4 = datetime(wy, 1, 4, tzinfo=timezone.utc)
        monday = jan4 - timedelta(days=jan4.weekday())
        monday = monday + timedelta(days=(wn - 1) * 7)
        if unit in ("day", "week"):
            nxt = monday + timedelta(days=(count if unit == "day" else 7 * count))
        else:
            nxt = add_months(monday.year, monday.month, monday.day)
        p = _iso_week_parts(nxt)
        return f"{p['wy']}-W{_pad2(p['wn'])}"
    raise ValueError(f'derivePeriodLabel: \'{every}\' cannot advance a {shp} label ("{current}")')
