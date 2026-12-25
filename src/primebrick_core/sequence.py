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
from datetime import datetime, timezone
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
