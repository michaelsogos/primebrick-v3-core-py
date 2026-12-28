"""field_validation — the single source of truth for entity FIELD
validation rules (python port of primebrick-v3-core/src/field-validation.ts).

The complete value-level machine: `check_field_value` (per-column type
coherence, format vocabulary, numeric exactness, json_schema embedding,
sequence directives), `check_entity_fields` (entity-level composition —
required/managed/immutable/write_once/pair-atomicity), `json_schema_check`
(the portable schema subset). The W-IANA presence/pair subset is preserved
verbatim inside the completed machine — same rules, same order.

Byte-parity notes the python reality forces explicit (ledgered, never
silent):

  - JS string `.length` counts UTF-16 CODE UNITS — python len() counts code
    points. max_length/min_length/pattern-adjacent length checks use
    `_js_strlen` (encode utf-16-le) so an astral-plane character counts 2
    exactly like the reference.
  - python `bool` is a subclass of `int` — JS `typeof` never confuses them.
    Every numeric/integer gate excludes bool explicitly FIRST.
  - bigint materializes as python int — the arbitrary-precision integer IS
    the native type; the reference's Number() conversion step is a no-op
    here by construction.
  - decimal exactness is stdlib decimal.Decimal — the semantics the
    reference reaches through @primebrick/decimal is native in python.
  - `isDateTime` mirrors the ISO/RFC3339-parseable branch of the JS Date
    grammar. The JS-lenient month-name forms ("15 march 2026") are an
    implementation-defined grammar even across JS runtimes — diverged
    deliberately, ledgered in the wave plan (never contract: the vectors
    carry only universally-agreeing cases).
  - `new URL()` acceptance is emulated with a scheme+authority structural
    check — the WHATWG grammar's exotica are ledgered fringe.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from .ext_json import dumps as ext_json_dumps
from .numeric_kind import numeric_kind_of
from .sequence import (
    parse_grace_spec,
    parse_revive_spec,
    parse_sequence_pattern,
    render_sequence_value,
    validate_sequence_partitions,
)

__all__ = [
    "check_entity_fields",
    "check_field_value",
    "field_issue",
    "json_schema_check",
    "parse_sequence_directive",
    "MIN_SCHEDULE_INTERVAL_MS",
    "schedule_spec_error",
    "is_valid_schedule_spec",
]


def field_issue(path: str, code: str, message: str) -> dict[str, str]:
    """One wire-validation issue — the plain-dict shape the SDK serializes
    into ValidationError.extra.issues (path/code/message, never more)."""
    return {"path": path, "code": code, "message": message}


def _kmsg(key: str, params: Mapping[str, Any] | None = None) -> str:
    """i18n carrier — the message is a TRANSLATION KEY, never prose:
    `app.common.validation.<token>` suffixed `|<json-params>` when
    parameterized (the translateError wire format)."""
    if params is None:
        return key
    return f"{key}|{ext_json_dumps(params)}"


def _js_strlen(v: str) -> int:
    """JS `.length` semantics — UTF-16 code units, never python code points."""
    return len(v.encode("utf-16-le")) // 2


# ---------------------------------------------------------------------------
# Shared format predicates — ONE implementation, every consumer delegates here.
# ---------------------------------------------------------------------------

EMAIL_REGEX = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def is_email(v: str) -> bool:
    return EMAIL_REGEX.search(v) is not None


def is_valid_url(v: str) -> bool:
    """`new URL()` acceptance emulation — absolute scheme + authority, no
    whitespace/control characters. The WHATWG exotica (backslash auth
    separators, unicode domain edge cases) are ledgered fringe."""
    if not isinstance(v, str) or len(v) == 0 or len(v) > 2083:
        return False
    if any(ch.isspace() or ord(ch) < 0x20 for ch in v):
        return False
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):(//)?(.*)$", v, re.DOTALL)
    if not m:
        return False
    scheme = m.group(1).lower()
    rest = m.group(3)
    # special schemes (http/https/ws/wss/ftp) require the authority form
    if scheme in ("http", "https", "ws", "wss", "ftp"):
        if not v.lower().startswith(f"{scheme}://"):
            return False
        authority = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if authority == "":
            return False
    return True


# NATS subject grammar — wildcard-permitting (`*` segment, `>` tail),
# mirroring validateEventsDeclaration (sdk) and the form's isValidNatsSubject.
_SUBJECT_SEGMENT = re.compile(r"^[A-Za-z0-9_-]+$")


def is_valid_nats_subject(subject: Any) -> bool:
    if not isinstance(subject, str) or len(subject) == 0 or any(ch.isspace() for ch in subject):
        return False
    segs = subject.split(".")
    for i, s in enumerate(segs):
        if s == "*":
            continue
        if s == ">":
            return i == len(segs) - 1
        if not _SUBJECT_SEGMENT.match(s):
            return False
    return True


def is_color_hex(v: str) -> bool:
    """`#RGB`/`#RRGGBB`/`#RRGGBBAA` hex color."""
    return re.match(r"^#[0-9a-fA-F]{3,8}$", v) is not None


def is_iso_date(v: str) -> bool:
    """`YYYY-MM-DD` with real calendar semantics."""
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", v):
        return False
    try:
        y, mo, d = int(v[0:4]), int(v[5:7]), int(v[8:10])
        import datetime as _dt

        _dt.date(y, mo, d)
        return True
    except ValueError:
        return False


def is_clock_time(v: str) -> bool:
    """`HH:MM`/`HH:MM:SS` 24h clock."""
    return re.match(r"^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$", v) is not None


def is_datetime(v: str) -> bool:
    """Parseable ISO/RFC3339 datetime — the universally-defined branch of the
    JS Date grammar. The lenient month-name forms are diverged deliberately
    (implementation-defined even across JS runtimes — ledgered, never
    contract)."""
    if not isinstance(v, str) or v.strip() == "":
        return False
    text = v.strip()
    try:
        _parse_instant(text)
        return True
    except ValueError:
        return False


def _parse_instant(text: str) -> datetime:
    """ISO-8601/RFC3339 instant parser — accepts the forms JS Date parses
    deterministically: date-only, datetime with T or space separator,
    optional fractional seconds, Z or numeric offset."""
    t = text.strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", t):
        t = f"{t}T00:00:00"
    if " " in t and "T" not in t:
        t = t.replace(" ", "T", 1)
    if re.search(r"\dZ$", t):
        t = t[:-1] + "+00:00"
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is None:
        # JS parses offset-less datetimes as LOCAL time, but for validation
        # purposes parseability is the only question — the instant itself
        # never leaves the predicate.
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def is_phone(v: str) -> bool:
    """`+`/`00` optional E.164-ish phone — intentionally permissive."""
    return re.match(r"^\+?[0-9][0-9 ()-]{4,}$", v) is not None


# ---- schedule_spec grammar (pure — no croner dependency) ------------------

_EVERY_RE = re.compile(r"^@every\s+(\d+)([smhd])$")
_EVERY_UNIT_MS = {"s": 1_000, "m": 60_000, "h": 3_600_000, "d": 86_400_000}

# The floor every recurring spec must respect: one minute. The 5-field
# cron grammar is already minute-floored by design, so `@every` — the only
# grammar able to go sub-minute — must not undercut it.
MIN_SCHEDULE_INTERVAL_MS = 60_000


def schedule_every_ms(spec: str) -> int | None:
    """`@every` interval in ms, or None when `spec` is not an `@every` spec."""
    m = _EVERY_RE.match(spec.strip())
    return int(m.group(1)) * _EVERY_UNIT_MS[m.group(2)] if m else None


_CRON_NAMES = {
    "month": {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
              "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12},
    "dow": {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6},
}
_CRON_RANGES = [
    (0, 59),   # minute
    (0, 23),   # hour
    (1, 31),   # day of month
    (1, 12),   # month
    (0, 7),    # day of week (0 and 7 = Sunday)
]


def _cron_atom_value(tok: str, field_idx: int) -> int | None:
    name_map = _CRON_NAMES["month"] if field_idx == 3 else _CRON_NAMES["dow"] if field_idx == 4 else None
    if name_map is not None and tok.lower() in name_map:
        return name_map[tok.lower()]
    if not re.match(r"^\d+$", tok):
        return None
    return int(tok)


def _cron_field_valid(field: str, field_idx: int) -> bool:
    lo, hi = _CRON_RANGES[field_idx]

    def bound(v: int | None) -> bool:
        return v is not None and lo <= v <= hi

    for part in field.split(","):
        if part == "" or part == "?":
            return part == "?" and field_idx in (2, 4)
        slash = part.split("/")
        if len(slash) > 2:
            return False
        base, step = slash[0], slash[1] if len(slash) == 2 else None
        if step is not None and (not re.match(r"^\d+$", step) or int(step) == 0):
            return False
        if base == "*":
            continue
        rng = base.split("-")
        if len(rng) > 2:
            return False
        if not bound(_cron_atom_value(rng[0], field_idx)):
            return False
        if len(rng) == 2 and not bound(_cron_atom_value(rng[1], field_idx)):
            return False
    return True


def schedule_spec_error(raw: Any) -> str | None:
    """`schedule_spec` grammar: `@every <n>[smhd]` (>= MIN_SCHEDULE_INTERVAL_MS),
    `@at <RFC3339>` or a 5-field cron. Returns "invalid" | "below_min_interval"
    | None — the floor gets its own key so the form can say WHY, not just THAT."""
    if not isinstance(raw, str):
        return "invalid"
    spec = raw.strip()
    if spec == "":
        return "invalid"
    if spec.startswith("@every"):
        ms = schedule_every_ms(spec)
        if ms is None:
            return "invalid"
        return "below_min_interval" if ms < MIN_SCHEDULE_INTERVAL_MS else None
    if spec.startswith("@at"):
        rest = spec[3:].strip()
        return None if rest != "" and is_datetime(rest) else "invalid"
    if spec.startswith("@"):
        return "invalid"
    parts = re.split(r"\s+", spec)
    if len(parts) != 5:
        return "invalid"
    return None if all(_cron_field_valid(f, i) for i, f in enumerate(parts)) else "invalid"


def is_valid_schedule_spec(raw: Any) -> bool:
    return schedule_spec_error(raw) is None


# ---------------------------------------------------------------------------
# Identifier-family tokens — the canonical name-grammar vocabulary, usable
# BOTH as MetaColumn.format and as a JSON-Schema format string.
# ---------------------------------------------------------------------------

UUID_REGEX = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
IDENTIFIER_RE = re.compile(r"^[a-z0-9]([a-z0-9._-]*[a-z0-9])?$")
SNAKE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
DOTTED_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
DOTTED_GLOB_RE = re.compile(r"^([a-z][a-z0-9_]*|\*)(\.([a-z][a-z0-9_]*|\*))*$")
SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
NO_SPACE_RE = re.compile(r"^\S+$")
LANG_RE = re.compile(r"^[a-z]{2,3}(?:-[a-zA-Z0-9]{2,8})*$")


def is_identifier(v: str) -> bool:
    return IDENTIFIER_RE.match(v) is not None


def is_snake_key(v: str) -> bool:
    return SNAKE_KEY_RE.match(v) is not None


def is_dotted_key(v: str) -> bool:
    return DOTTED_KEY_RE.match(v) is not None


def is_dotted_glob(v: str) -> bool:
    return DOTTED_GLOB_RE.match(v) is not None


def is_slug(v: str) -> bool:
    return SLUG_RE.match(v) is not None


def is_no_space(v: str) -> bool:
    return NO_SPACE_RE.match(v) is not None


def is_lang(v: str) -> bool:
    return LANG_RE.match(v) is not None


# ---------------------------------------------------------------------------
# parse_sequence_directive — the ONLY accepted wire shape for a
# format:"sequence" column. Returns the parsed directive dict or None
# (shape/decl violation — the caller emits the sequence_directive issue).
# A literal value is never writable: the repository resolves the directive
# in-transaction.
# ---------------------------------------------------------------------------

def _is_exact_int(v: Any) -> bool:
    """python mirror of JS `typeof v === "bigint"` — the arbitrary-precision
    integer. bool excluded FIRST (python bool subclasses int, JS never does)."""
    return type(v) is int


def parse_sequence_directive(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    keys = list(raw.keys())
    if len(keys) != 1 or keys[0] != "seq":
        return None
    seq = raw["seq"]
    # `{seq:"<uuid>"}` — select by uuid.
    if isinstance(seq, str):
        return {"seq": seq} if UUID_REGEX.match(seq) else None
    if not isinstance(seq, dict):
        return None
    skeys = list(seq.keys())
    # Allocation context — sez slot values + business date; allowed on every
    # object form, slot-compat checked against the pattern when it's known.
    CTX = ("sez", "sez2", "sez3", "at")
    ctx: dict[str, str] = {}
    for k in CTX:
        if k not in seq:
            continue
        if not isinstance(seq[k], str) or len(seq[k]) == 0:
            return None
        ctx[k] = seq[k]
    if "at" in ctx and not is_datetime(ctx["at"]):
        return None
    base = {k for k in skeys if k not in CTX}
    # `{seq:{uuid:"…"}}` — select an existing sequence.
    if len(base) == 1 and "uuid" in base and isinstance(seq.get("uuid"), str) and UUID_REGEX.match(seq["uuid"]):
        return {"seq": {"uuid": seq["uuid"], **ctx}}
    # `{seq:{pattern, step, start, tz?}}` — on-the-fly definition; bigint-only
    # step/start exactly like the reference (plain-JSON clients cannot
    # express this form — the tagged codec carries the integer type).
    if not all(k in ("pattern", "step", "start", "tz") for k in base):
        return None
    if not isinstance(seq.get("pattern"), str) or len(seq["pattern"]) == 0:
        return None
    try:
        parsed = parse_sequence_pattern(seq["pattern"])
    except Exception:
        return None
    if not _is_exact_int(seq.get("step")) or seq["step"] == 0:
        return None
    if not _is_exact_int(seq.get("start")):
        return None
    tz = seq.get("tz")
    if tz is not None:
        if not isinstance(tz, str):
            return None
        try:
            from zoneinfo import ZoneInfo

            ZoneInfo(tz)
        except Exception:
            return None
    # Sez slots must match the pattern exactly — a missing slot or a surplus
    # key mis-keys the counter silently.
    slots: dict[str, str] = {}
    if "sez" in ctx:
        slots["sez"] = ctx["sez"]
    if "sez2" in ctx:
        slots["sez2"] = ctx["sez2"]
    if "sez3" in ctx:
        slots["sez3"] = ctx["sez3"]
    try:
        validate_sequence_partitions(parsed, slots)
    except Exception:
        return None
    decl = {"pattern": seq["pattern"], "step": seq["step"], "start": seq["start"], "tz": tz}
    return {"seq": {**decl, **ctx}}


# ---------------------------------------------------------------------------
# jsonSchemaCheck — the portable JSON-Schema subset checker.
# ---------------------------------------------------------------------------

FORMAT_CHECKS = {
    "email": is_email,
    "uuid": lambda v: UUID_REGEX.match(v) is not None,
    "uri": is_valid_url,
    "url": is_valid_url,
    "date-time": is_datetime,
    "date": is_iso_date,
    "time": is_clock_time,
    "identifier": is_identifier,
    "snake_key": is_snake_key,
    "dotted_key": is_dotted_key,
    "dotted_glob": is_dotted_glob,
    "slug": is_slug,
    "no_space": is_no_space,
    "lang": is_lang,
}


def _validation_format_key(fmt: str) -> str:
    return f"app.common.validation.{fmt}"


# `expected_type` is a PER-TYPE key family — a type name is a noun whose
# article and gender change per language, so no {types} template can carry
# it through seven languages. A null union arm means "optional", never a
# displayable noun.
_EXPECTED_TYPE_NAMES = frozenset(("string", "number", "integer", "boolean", "array", "object"))


def _expected_type_msg(types) -> str:
    named = [t for t in types if isinstance(t, str) and t != "null"]
    if len(named) == 1 and named[0] in _EXPECTED_TYPE_NAMES:
        return f"app.common.validation.expected_type.{named[0]}"
    return _kmsg("app.common.validation.expected_type", {"types": ", ".join(named)})


def _json_type_matches(value: Any, type_name: str) -> bool:
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "number":
        # wire integers materialize as python int — every int IS the number
        # it represents (bool excluded first, always).
        return (type(value) is int or isinstance(value, float)) and not isinstance(value, bool)
    if type_name == "integer":
        if type(value) is int:
            return True
        return isinstance(value, float) and not isinstance(value, bool) and value.is_integer()
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "array":
        return isinstance(value, list)
    if type_name == "object":
        return isinstance(value, dict)
    if type_name == "null":
        return value is None
    return True  # unknown type keyword — do not fail on it


def _json_value_equals(schema_literal: Any, value: Any) -> bool:
    """Numeric-aware equality for enum/const — a wire integer must match the
    schema's numeric literal. Everything else strict-equals; bool never
    numeric-equals (python bool subclasses int — JS never confuses them)."""
    if type(schema_literal) is type(value) and schema_literal == value:
        # same-type equality — but float NaN never equals; json never carries
        # NaN so the strict path is safe here
        return True
    if isinstance(schema_literal, bool) or isinstance(value, bool):
        return False
    if isinstance(schema_literal, (int, float)) and isinstance(value, (int, float)):
        return schema_literal == value
    return False


def _join_path(base: str, key: str) -> str:
    return f"{base}.{key}" if base else key


def json_schema_check(value: Any, schema: Mapping[str, Any], path: str = "") -> list[dict[str, str]]:
    out: list[dict[str, str]] = []

    def at(code: str, message: str, sub: str = "") -> None:
        out.append(field_issue(sub or path, code, message))

    raw_type = schema.get("type")
    if raw_type is not None:
        types = raw_type if isinstance(raw_type, list) else [raw_type]
        if not any(isinstance(t, str) and _json_type_matches(value, t) for t in types):
            at("invalid_type", _expected_type_msg(types))
            return out  # type mismatch — deeper checks are meaningless
    if isinstance(schema.get("enum"), list) and not any(_json_value_equals(e, value) for e in schema["enum"]):
        at("not_in_vocab", "app.common.validation.not_in_vocab")
    if "const" in schema and not _json_value_equals(schema["const"], value):
        at("schema_mismatch", _kmsg("app.common.validation.must_equal", {"value": ext_json_dumps(schema["const"])}))

    if isinstance(value, str):
        vlen = _js_strlen(value)
        if isinstance(schema.get("minLength"), (int, float)) and not isinstance(schema.get("minLength"), bool) and vlen < schema["minLength"]:
            at("too_small", _kmsg("app.common.validation.min_chars", {"count": schema["minLength"]}))
        if isinstance(schema.get("maxLength"), (int, float)) and not isinstance(schema.get("maxLength"), bool) and vlen > schema["maxLength"]:
            at("too_big", _kmsg("app.common.validation.max_chars", {"count": schema["maxLength"]}))
        # format before pattern: zod projects BOTH for .email()/.uuid()/
        # friends, so when the format check fails the pattern issue is
        # guaranteed redundant — emit one.
        format_failed = False
        fmt = FORMAT_CHECKS.get(schema["format"]) if isinstance(schema.get("format"), str) else None
        if fmt and not fmt(value):
            format_failed = True
            at("invalid_string", _validation_format_key(schema["format"]))
        if not format_failed and isinstance(schema.get("pattern"), str):
            try:
                if not re.search(schema["pattern"], value):
                    at("invalid_string", "app.common.validation.regex_mismatch")
            except re.error:
                pass  # unverifiable pattern — never fail-closed on it

    if type(value) is int or (isinstance(value, float) and not isinstance(value, bool)):
        num = value
        if isinstance(schema.get("minimum"), (int, float)) and not isinstance(schema.get("minimum"), bool) and num < schema["minimum"]:
            at("too_small", _kmsg("app.common.validation.minimum", {"min": schema["minimum"]}))
        if isinstance(schema.get("maximum"), (int, float)) and not isinstance(schema.get("maximum"), bool) and num > schema["maximum"]:
            at("too_big", _kmsg("app.common.validation.maximum", {"max": schema["maximum"]}))
        if isinstance(schema.get("exclusiveMinimum"), (int, float)) and not isinstance(schema.get("exclusiveMinimum"), bool) and num <= schema["exclusiveMinimum"]:
            at("too_small", _kmsg("app.common.validation.exclusive_minimum", {"min": schema["exclusiveMinimum"]}))
        if isinstance(schema.get("exclusiveMaximum"), (int, float)) and not isinstance(schema.get("exclusiveMaximum"), bool) and num >= schema["exclusiveMaximum"]:
            at("too_big", _kmsg("app.common.validation.exclusive_maximum", {"max": schema["exclusiveMaximum"]}))
        if isinstance(schema.get("multipleOf"), (int, float)) and not isinstance(schema.get("multipleOf"), bool) and schema["multipleOf"] != 0 and num % schema["multipleOf"] != 0:
            at("schema_mismatch", _kmsg("app.common.validation.multiple_of", {"of": schema["multipleOf"]}))

    if isinstance(value, list):
        if isinstance(schema.get("minItems"), (int, float)) and not isinstance(schema.get("minItems"), bool) and len(value) < schema["minItems"]:
            at("too_small", _kmsg("app.common.validation.min_items", {"count": schema["minItems"]}))
        if isinstance(schema.get("maxItems"), (int, float)) and not isinstance(schema.get("maxItems"), bool) and len(value) > schema["maxItems"]:
            at("too_big", _kmsg("app.common.validation.max_items", {"count": schema["maxItems"]}))
        items = schema.get("items")
        if isinstance(items, dict):
            for i, item in enumerate(value):
                out.extend(json_schema_check(item, items, f"{path}[{i}]"))

    if isinstance(value, dict):
        if isinstance(schema.get("required"), list):
            for k in schema["required"]:
                if isinstance(k, str) and k not in value:
                    at("required", "app.common.validation.required", _join_path(path, k))
        properties = schema.get("properties")
        additional = schema.get("additionalProperties")
        for key, v in value.items():
            prop = properties.get(key) if isinstance(properties, dict) else None
            if isinstance(prop, dict):
                out.extend(json_schema_check(v, prop, _join_path(path, key)))
            elif isinstance(additional, dict):
                out.extend(json_schema_check(v, additional, _join_path(path, key)))
            # additionalProperties:false — intentionally not enforced (zod strip semantics)
    return out


# ---------------------------------------------------------------------------
# check_field_value — per-column rules (the wire value, already parsed).
# ---------------------------------------------------------------------------

def _is_numeric_column(col: Mapping[str, Any]) -> bool:
    """Numeric gate — numeric_kind_of is the single kind resolver (canonical
    pg names AND standard spellings, type:"number"/ref_count, number/money
    formats)."""
    return numeric_kind_of(col) is not None


def _is_json_column(col: Mapping[str, Any]) -> bool:
    return col.get("format") == "json" or col.get("pg_type") in ("jsonb", "json")


def _decimal_of(value: Any) -> Decimal | None:
    """Exact-decimal materialization mirroring dec(): accepts Decimal
    instances, canonical/wire strings, ints (the bigint wire form) and
    floats. A float converts through its shortest-roundtrip decimal text —
    the same digits JS String(number) produces for ordinary magnitudes —
    never through the binary expansion."""
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if type(value) is int:
        return Decimal(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        try:
            return Decimal(repr(value))
        except InvalidOperation:
            return None
    if isinstance(value, str):
        try:
            d = Decimal(value.strip() if value.strip() != "" else value)
        except InvalidOperation:
            return None
        # Decimal() accepts some forms the reference grammar refuses
        # (exotic whitespace, underscores in py>=3.11? no — Decimal is
        # strict) — but it ACCEPTS 'Infinity'/'NaN' spellings, which are not
        # valid JSON wire decimals: refuse them exactly like dec() does.
        if d.is_nan() or d.is_infinite():
            return None
        return d
    return None


def check_field_value(col: Mapping[str, Any], value: Any, path: str | None = None) -> list[dict[str, str]]:
    """Validate one column's wire value (JSON fields already parsed).
    `required` handled by the caller (check_entity_fields)."""
    p = path if path is not None else col.get("key")
    out: list[dict[str, str]] = []

    def at(code: str, message: str, sub: str | None = None) -> None:
        out.append(field_issue(sub if sub is not None else p, code, message))

    # Seq-bound: the wire value is a SEQUENCE DIRECTIVE, never the literal —
    # the repository resolves it in-transaction. Checked before every type
    # branch: the directive object is not the column type.
    if col.get("format") == "sequence":
        dir_ = parse_sequence_directive(value)
        if dir_ is None:
            at("schema_mismatch", "app.common.validation.sequence_directive")
            return out
        # D4-A: an expr directive whose rendered `start` value overflows the
        # column can only fail at INSERT — reject it here.
        seq = dir_.get("seq")
        if isinstance(seq, dict) and "pattern" in seq and isinstance(col.get("max_length"), (int, float)) and not isinstance(col.get("max_length"), bool):
            try:
                rendered = render_sequence_value(
                    parse_sequence_pattern(seq["pattern"]),
                    seq["start"],
                    datetime.now(timezone.utc),
                    tz=seq.get("tz"),
                )
                if _js_strlen(rendered) > col["max_length"]:
                    at("too_big", _kmsg("app.common.validation.max_chars", {"count": col["max_length"]}))
            except Exception:
                pass  # {sez} partitions are supplied at write — the resolver enforces
        return out

    if col.get("type") == "boolean" or col.get("pg_type") == "boolean":
        if not isinstance(value, bool):
            at("invalid_type", _expected_type_msg(["boolean"]))
        return out

    if _is_numeric_column(col):
        if numeric_kind_of(col) == "decimal":
            # Exact path — pg numeric/format:"money" values compare through
            # Decimal so bounds keep full precision.
            d = _decimal_of(value)
            if d is None:
                at("invalid_type", _expected_type_msg(["number"]))
                return out
            if col.get("unsigned") and d < 0:
                at("too_small", _kmsg("app.common.validation.minimum", {"min": 0}))
            if isinstance(col.get("min"), (int, float)) and not isinstance(col.get("min"), bool) and d < Decimal(repr(col["min"])):
                at("too_small", _kmsg("app.common.validation.minimum", {"min": col["min"]}))
            if isinstance(col.get("max"), (int, float)) and not isinstance(col.get("max"), bool) and d > Decimal(repr(col["max"])):
                at("too_big", _kmsg("app.common.validation.maximum", {"max": col["max"]}))
            return out
        # number/bigint kinds — wire integers materialize as python int.
        num = value
        if not ((type(num) is int or isinstance(num, float)) and not isinstance(num, bool)) or (isinstance(num, float) and math.isnan(num)):
            at("invalid_type", _expected_type_msg(["number"]))
            return out
        if col.get("unsigned") and num < 0:
            at("too_small", _kmsg("app.common.validation.minimum", {"min": 0}))
        if isinstance(col.get("min"), (int, float)) and not isinstance(col.get("min"), bool) and num < col["min"]:
            at("too_small", _kmsg("app.common.validation.minimum", {"min": col["min"]}))
        if isinstance(col.get("max"), (int, float)) and not isinstance(col.get("max"), bool) and num > col["max"]:
            at("too_big", _kmsg("app.common.validation.maximum", {"max": col["max"]}))
        return out

    if _is_json_column(col):
        if col.get("json_schema"):
            for i in json_schema_check(value, col["json_schema"]):
                at(
                    "schema_mismatch" if i["code"] == "invalid_type" else i["code"],
                    i["message"],
                    _join_path(p, i["path"]) if i["path"] else p,
                )
        return out

    # string-ish columns
    if not isinstance(value, str):
        at("invalid_type", _expected_type_msg(["string"]))
        return out
    vlen = _js_strlen(value)
    if isinstance(col.get("max_length"), (int, float)) and not isinstance(col.get("max_length"), bool) and vlen > col["max_length"]:
        at("too_big", _kmsg("app.common.validation.max_chars", {"count": col["max_length"]}))
    if isinstance(col.get("min_length"), (int, float)) and not isinstance(col.get("min_length"), bool) and vlen < col["min_length"]:
        at("too_small", _kmsg("app.common.validation.min_chars", {"count": col["min_length"]}))

    # `format` before `pattern` — same dedupe as json_schema_check: when
    # the format check fails the pattern issue is redundant.
    issues_before_format = len(out)

    def fmt_fail() -> None:
        if col.get("format"):
            at("invalid_string", _validation_format_key(col["format"]))

    fmt = col.get("format")
    if fmt == "email":
        if not is_email(value):
            fmt_fail()
    elif fmt == "url":
        if not is_valid_url(value):
            fmt_fail()
    elif fmt == "nats_subject":
        if not is_valid_nats_subject(value):
            fmt_fail()
    elif fmt == "schedule_spec":
        spec_err = schedule_spec_error(value)
        # The floor gets its own key — "runs too often" is not "invalid
        # format" and the user must know the minimum exists.
        if spec_err == "below_min_interval":
            at("schema_mismatch", "app.common.validation.schedule_spec_min_interval")
        elif spec_err:
            fmt_fail()
    elif fmt == "color_hex":
        if not is_color_hex(value):
            fmt_fail()
    elif fmt == "phone":
        if not is_phone(value):
            fmt_fail()
    elif fmt == "date":
        if not is_iso_date(value):
            fmt_fail()
    elif fmt == "datetime":
        if not is_datetime(value):
            fmt_fail()
    elif fmt == "time":
        if not is_clock_time(value):
            fmt_fail()
    elif fmt == "identifier":
        if not is_identifier(value):
            fmt_fail()
    elif fmt == "snake_key":
        if not is_snake_key(value):
            fmt_fail()
    elif fmt == "dotted_key":
        if not is_dotted_key(value):
            fmt_fail()
    elif fmt == "dotted_glob":
        if not is_dotted_glob(value):
            fmt_fail()
    elif fmt == "slug":
        if not is_slug(value):
            fmt_fail()
    elif fmt == "no_space":
        if not is_no_space(value):
            fmt_fail()
    elif fmt == "lang":
        if not is_lang(value):
            fmt_fail()
    elif fmt == "sequence_pattern":
        # Authored pattern string — the SAME parser the wire directive and
        # the form widget run; the verdict can never drift.
        try:
            parse_sequence_pattern(value)
        except Exception:
            fmt_fail()
    elif fmt == "revive_interval":
        # axis grammar: `'N unit'` interval or the `'at <ISO>'` pin.
        if not parse_revive_spec(value):
            fmt_fail()
    elif fmt == "revive_offset":
        # the switch axis — interval or `'until <ISO>'`.
        if not parse_grace_spec(value):
            fmt_fail()

    if len(out) == issues_before_format and isinstance(col.get("pattern"), str) and col["pattern"] != "":
        try:
            if not re.search(col["pattern"], value):
                at("invalid_string", "app.common.validation.regex_mismatch")
        except re.error:
            pass  # authored pattern invalid — config bug, not a value failure

    if col.get("type") == "badge" and isinstance((col.get("badge") or {}).get("values"), dict):
        vocab = col["badge"]["values"]
        # jsonb-array storage means the column IS a value set: every element
        # must be in the declared vocabulary. Scalar storage keeps the
        # single-membership check.
        if isinstance(value, list):
            if any(not isinstance(entry, str) or entry not in vocab for entry in value):
                at("not_in_vocab", "app.common.validation.not_in_vocab")
        elif value not in vocab:
            at("not_in_vocab", "app.common.validation.not_in_vocab")
    return out


# ---------------------------------------------------------------------------
# check_entity_fields — entity-level wire validation.
# ---------------------------------------------------------------------------

def check_entity_fields(
    meta: Mapping[str, Any],
    entity: Mapping[str, Any],
    *,
    partial: bool = False,
    existing: Mapping[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Validate a wire entity object against `meta.columns` — mirror of
    checkEntityFields (field-validation.ts).

    Required = `nullable is False` AND client-writable: `audited` columns,
    `meta.uid` (server-generated identity), `managed` columns (server-filled
    keys), `kind calculated/virtual` (server-computed read projections),
    seq-bound and db_default columns (the write completes by construction)
    are system-managed — an absent one is NOT a violation. A PRESENT empty
    value still fails `nullable is False` — clients must not send managed
    fields at all. Presence semantics are the reference contract verbatim:
    KEY presence, never value-nullness. Unknown entity keys are ignored.
    """
    out: list[dict[str, str]] = []
    columns = meta.get("columns") or []
    uid = meta.get("uid")
    for col in columns:
        key = col.get("key")
        present = key in entity
        if not present:
            managed = (
                col.get("audited") is True
                or key == uid
                or col.get("managed") is True
                or col.get("kind") in ("calculated", "virtual")
                # Seq-bound: absent on create = allocate from the field's
                # default sequence — the directive is optional input,
                # never a literal.
                or col.get("seq") is not None
                # db_default: the physical defaultSql completes the write
                # when the key is absent — omission is completable by
                # construction, never an incomplete write.
                or col.get("db_default") is True
            )
            if not partial and col.get("nullable") is False and not managed:
                out.append(field_issue(key, "required", "app.common.validation.required"))
            continue
        # `immutable` is create-set / frozen afterwards — its presence in an
        # update payload is a contract violation in itself (the merged-value
        # question never arises: the field is simply not writable on update).
        # Relation edge ends are the first producers (@Relation injects it);
        # create (`not partial`) is exempt — create IS the write that sets it.
        if partial is True and col.get("immutable") is True:
            out.append(field_issue(key, "immutable", "app.common.validation.immutable"))
            continue
        value = entity[key]
        # `write_once` is the until-set lifecycle (NOT immutable): writable
        # while the row holds no value, frozen forever once set — absolute,
        # no correction path: a same-value rewrite IS a write on a frozen
        # column, and clearing is one too. A touch = key present — the wire
        # carries no undefined, so a present key IS a defined value (a null
        # write on a frozen column is the clearing attempt, refused alike).
        # Evaluated only when the caller passes the pre-write row state;
        # writing a still-empty column is the legitimate first write.
        if partial is True and col.get("write_once") is True and existing is not None:
            cur = existing.get(key)
            if cur is not None and cur != "":
                out.append(field_issue(key, "write_once", "app.common.validation.write_once"))
                continue
        if value is None or value == "":
            if col.get("nullable") is False:
                out.append(field_issue(key, "required", "app.common.validation.required"))
            continue
        out.extend(check_field_value(col, value))

    # ── `@IanaOf` pair atomicity — the instant+zone pair is ONE logical
    #    field: any write carrying exactly ONE of the two columns is a
    #    malformed write of that field, on create and update alike.
    #    Presence-based and stateless — the pair either travels together
    #    or not at all (both-null is a coherent write; one-absent never
    #    is). The pairing fact lives on the INSTANT column's meta
    #    (`datetime_iana_toggle.record_iana_field`); the issue lands on
    #    the MISSING partner so the writer learns what to add, not what
    #    to remove.
    for col in columns:
        toggle = col.get("datetime_iana_toggle") or {}
        zone_key = toggle.get("record_iana_field")
        if not isinstance(zone_key, str) or len(zone_key) == 0:
            continue
        has_instant = col.get("key") in entity
        has_zone = zone_key in entity
        if has_instant != has_zone:
            missing = zone_key if has_instant else col.get("key")
            out.append(field_issue(missing, "incomplete_pair", "app.common.validation.incomplete_pair"))
    return out
