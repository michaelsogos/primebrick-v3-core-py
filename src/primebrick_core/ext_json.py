"""
ext_json.py — Primebrick ext-json wire codec (python implementation).

Contract: primebrick-v3-fabric-spec `spec/ext-json.md` v0.1.0, measured against
`golden/ext-json/vectors.json` (20 ser + 15 des + 10 neg canonical cases).
Implemented FROM THE CONTRACT and the divergence chapters
(`registry/divergence/integers-and-bigint.md`, `object-key-order.md`) —
never transliterated from the TypeScript fixtures.

Hard contract points encoded here:

- Every integer-valued JSON number token materializes as int (python's
  arbitrary-precision integer IS the bigint analog) with exact digits at any
  length. Exponent/decimal-point forms become int only when integer-valued
  within the IEEE-754 safe domain (spec §4.1); outside that domain the
  behavior is unspecified in v0.1.0 — this implementation degrades to float
  (documented choice, never digit approximation of plain integer tokens).
- Serialization emits bare number tokens — no markers, no string quoting,
  no type wrappers (spec §5, divergence chapter: bare-number encoding).
- Object key order is significant in both directions: python dicts preserve
  insertion order by language guarantee (3.7+), so the natural mapping is
  conforming — as long as nothing ever re-sorts. `sort_keys` is never used.
- Strict rejection with the contractual error taxonomy: every validation
  error carries the `ext-json:` marker and the exact message bodies the
  golden vectors capture (positions included — contractual at the golden
  positions per spec §6.2).
- The RFC7807 problem-details exception is shape-scoped and exactly one:
  inside an object carrying type/title/detail as strings, an integer
  `status` materializes as RFC7807StatusInt — an int subclass that behaves
  as a plain int in every userland operation but stays distinguishable at
  the codec boundary, because python has no number|bigint type split and
  the distinction exists only for cross-language contract observability.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

__all__ = ["dumps", "loads", "ExtJsonError", "RFC7807StatusInt"]

_SAFE_INTEGER_MAX = 9007199254740991  # 2^53 - 1 — spec §4.1 lexical scope

_WS = " \t\n\r"
_INT_RE = re.compile(r"-?(0|[1-9][0-9]*)$")
_DECEXP_RE = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?$")


class ExtJsonError(ValueError):
    """Strict-validation failure. str() carries the contractual text starting
    with the `ext-json:` marker — the part the conformance harness matches.
    Any engine-style prefix is irrelevant by contract (spec §6.2)."""


class RFC7807StatusInt(int):
    """An integer `status` inside an RFC7807 problem-details shape (spec §7).

    Python has no number|bigint distinction — int is arbitrary-precision — so
    this subclass exists purely to keep the contract boundary observable: it
    behaves exactly like int in userland (arithmetic, equality, ordering)
    while remaining isinstance-distinguishable for the codec/testee. It is
    never serialized differently: the wire token is the same bare number in
    both directions by contract.
    """


# ─── serialization ───────────────────────────────────────────────────────────

_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


def _write_string(s: str, out: list[str]) -> None:
    """JSON string emission matching the contract (spec §3.5): non-ASCII
    content emitted directly — never ASCII-escaped wholesale — while quotes,
    backslashes and control characters use the standard JSON escapes."""
    out.append('"')
    for ch in s:
        esc = _ESCAPES.get(ch)
        if esc is not None:
            out.append(esc)
        elif ord(ch) < 0x20:
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
    out.append('"')


def _write_number_float(f: float, out: list[str]) -> None:
    if f != f or f in (float("inf"), float("-inf")):
        raise ExtJsonError("ext-json: non-finite float is not representable in strict JSON")
    if f.is_integer():
        # spec §5.3 — integer-valued number inputs produce integer-looking
        # tokens on the wire. int(f) is the exact mathematical value of the
        # float; at huge magnitudes this emits every digit rather than the
        # JS-style exponent form — unspecified in contract v0.1.0, documented
        # in the divergence ledger, never hit by conformance vectors.
        out.append(str(int(f)))
    else:
        # python repr is shortest-round-trip, matching the shortest-round-trip
        # behavior of the reference for the conformance-exercised range.
        out.append(repr(f))


def _write(value, out: list[str]) -> None:
    # bool BEFORE int — python isinstance(True, int) is True (language trap).
    if value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif value is None:
        out.append("null")
    elif isinstance(value, int):
        # covers plain int AND RFC7807StatusInt — the wire never distinguishes
        out.append(str(value))
    elif isinstance(value, float):
        _write_number_float(value, out)
    elif isinstance(value, str):
        _write_string(value, out)
    elif isinstance(value, (list, tuple)):
        out.append("[")
        for i, item in enumerate(value):
            if i:
                out.append(",")
            _write(item, out)
        out.append("]")
    elif isinstance(value, dict):
        # insertion order IS wire order (spec §5.5) — python dicts preserve it
        # by language guarantee; nothing here ever sorts.
        out.append("{")
        for i, (key, item) in enumerate(value.items()):
            if i:
                out.append(",")
            if not isinstance(key, str):
                raise ExtJsonError(f"ext-json: non-string object key {key!r} is not representable")
            _write_string(key, out)
            out.append(":")
            _write(item, out)
        out.append("}")
    else:
        raise ExtJsonError(f"ext-json: value of type {type(value).__name__} is not ext-json serializable")


def dumps(value) -> str:
    """Serialize to compact ext-json wire text (spec §5, §3)."""
    out: list[str] = []
    _write(value, out)
    return "".join(out)


# ─── deserialization ─────────────────────────────────────────────────────────

class _Parser:
    """Strict recursive-descent JSON parser implementing the ext-json
    validation contract. The taxonomy and positions are contractual at the
    golden capture points (spec §6.2):

      duplicate key "K" @N     — N = first char of the duplicate key's VALUE
      unterminated string @N   — N = the string's opening quote
      unclosed or truncated input @N — N = position where input ended
      expected key string @N   — N = the offending character
      invalid literal <tok> @N — N = end of the scanned literal token
      mismatched closing bracket or trailing comma @N — trailing comma or
                                 wrong-bracket close (position not contractual)
    """

    def __init__(self, text: str):
        self.text = text
        self.pos = 0

    def error(self, msg: str, pos: int) -> ExtJsonError:
        return ExtJsonError(f"ext-json: {msg} @{pos}")

    def skip_ws(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos] in _WS:
            self.pos += 1

    def at_end(self) -> bool:
        return self.pos >= len(self.text)

    def parse(self):
        self.skip_ws()
        if self.at_end():
            raise self.error("unclosed or truncated input", self.pos)
        value = self.parse_value()
        self.skip_ws()
        if not self.at_end():
            raise self.error("trailing content after top-level value", self.pos)
        return value

    def parse_value(self):
        self.skip_ws()
        if self.at_end():
            raise self.error("unclosed or truncated input", self.pos)
        ch = self.text[self.pos]
        if ch == "{":
            return self.parse_object()
        if ch == "[":
            return self.parse_array()
        if ch == '"':
            return self.parse_string()
        if ch == "-" or ch.isdigit():
            return self.parse_number()
        if ch.isalpha():
            return self.parse_literal_word()
        raise self.error(f"unexpected character {ch!r}", self.pos)

    # ── literals: true / false / null, everything else invalid ──
    def parse_literal_word(self):
        start = self.pos
        while self.pos < len(self.text) and self.text[self.pos].isalpha():
            self.pos += 1
        word = self.text[start:self.pos]
        if word == "true":
            return True
        if word == "false":
            return False
        if word == "null":
            return None
        # scan end position is contractual: `undefined` in {"v":undefined} → @14
        raise self.error(f"invalid literal {word}", self.pos)

    # ── numbers: the §4.1 lexical discrimination, implemented here ──
    def parse_number(self):
        start = self.pos
        if self.text[self.pos] == "-":
            self.pos += 1
        while self.pos < len(self.text) and self.text[self.pos] in "0123456789.eE+-":
            # signs only legal right after e/E, but scanning the maximal run
            # first and validating after gives the invalid-literal taxonomy
            # the contract captures (token text + end position).
            if self.text[self.pos] in "+-" and self.text[self.pos - 1] not in "eE":
                break
            self.pos += 1
        token = self.text[start:self.pos]
        if not token or token == "-":
            raise self.error(f"invalid literal {token or self.text[self.pos]}", self.pos)
        if not _DECEXP_RE.match(token):
            # leading-zero forms land here: 01 is scanned whole, then rejected
            # with end-of-scan position — contractual ({"v":01} → @7).
            raise self.error(f"invalid literal {token}", self.pos)
        if _INT_RE.match(token):
            # plain integer lexical token — arbitrary precision, exact forever
            return int(token)
        # exponent or decimal-point form (spec §4.1.2): integer-valued within
        # the safe domain → int; otherwise float. Decimal evaluation is exact,
        # never a float roundtrip (which would contaminate integer-valuedness —
        # divergence chapter integers-and-bigint, python trap #1).
        try:
            dec = Decimal(token)
        except InvalidOperation:
            raise self.error(f"invalid literal {token}", self.pos)
        if dec == dec.to_integral_value() and abs(dec) <= _SAFE_INTEGER_MAX:
            return int(dec)
        return float(token)

    # ── strings ──
    def parse_string(self) -> str:
        quote_pos = self.pos  # unterminated reports the OPENING quote position
        self.pos += 1
        chars: list[str] = []
        while True:
            if self.at_end():
                raise self.error("unterminated string", quote_pos)
            ch = self.text[self.pos]
            if ch == '"':
                self.pos += 1
                return "".join(chars)
            if ch == "\\":
                self.pos += 1
                if self.at_end():
                    raise self.error("unterminated string", quote_pos)
                esc = self.text[self.pos]
                simple = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "t": "\t",
                          "n": "\n", "f": "\f", "r": "\r"}
                if esc in simple:
                    chars.append(simple[esc])
                    self.pos += 1
                elif esc == "u":
                    chars.append(self.parse_unicode_escape(quote_pos))
                else:
                    raise self.error(f"invalid escape \\{esc}", self.pos)
            elif ord(ch) < 0x20:
                raise self.error("unescaped control character in string", self.pos)
            else:
                chars.append(ch)
                self.pos += 1

    def parse_unicode_escape(self, quote_pos: int) -> str:
        # self.pos is at 'u'; consume u + 4 hex digits, joining surrogate pairs
        if self.pos + 5 > len(self.text):
            raise self.error("unterminated string", quote_pos)
        hexs = self.text[self.pos + 1:self.pos + 5]
        if len(hexs) != 4 or not all(c in "0123456789abcdefABCDEF" for c in hexs):
            raise self.error("invalid unicode escape", self.pos)
        self.pos += 5
        code = int(hexs, 16)
        if 0xD800 <= code <= 0xDBFF:
            # high surrogate — a low-surrogate pair must follow
            if self.text[self.pos:self.pos + 2] == "\\u" and self.pos + 6 <= len(self.text):
                lows = self.text[self.pos + 2:self.pos + 6]
                if all(c in "0123456789abcdefABCDEF" for c in lows):
                    low = int(lows, 16)
                    if 0xDC00 <= low <= 0xDFFF:
                        self.pos += 6
                        return chr(0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00))
            # lone surrogate: strict JSON engines disagree; contract is silent —
            # reject rather than emit a broken str (strict-validation spirit).
            raise self.error("lone high surrogate in string escape", self.pos)
        return chr(code)

    # ── arrays ──
    def parse_array(self) -> list:
        self.pos += 1  # consume [
        items: list = []
        self.skip_ws()
        if self.at_end():
            raise self.error("unclosed or truncated input", self.pos)
        if self.text[self.pos] == "]":
            self.pos += 1
            return items
        while True:
            items.append(self.parse_value())
            self.skip_ws()
            if self.at_end():
                raise self.error("unclosed or truncated input", self.pos)
            ch = self.text[self.pos]
            if ch == "]":
                self.pos += 1
                return items
            if ch == "}":
                raise self.error("mismatched closing bracket or trailing comma", self.pos)
            if ch != ",":
                raise self.error(f"expected comma or closing bracket, got {ch!r}", self.pos)
            self.pos += 1  # consume comma
            self.skip_ws()
            if self.at_end():
                raise self.error("unclosed or truncated input", self.pos)
            if self.text[self.pos] in "]}":
                raise self.error("mismatched closing bracket or trailing comma", self.pos)

    # ── objects: wire-order pairs, duplicate detection, RFC7807 shape ──
    def parse_object(self) -> dict:
        self.pos += 1  # consume {
        obj: dict = {}
        self.skip_ws()
        if self.at_end():
            raise self.error("unclosed or truncated input", self.pos)
        if self.text[self.pos] == "}":
            self.pos += 1
            return obj
        first = True
        while True:
            self.skip_ws()
            if self.at_end():
                raise self.error("unclosed or truncated input", self.pos)
            if self.text[self.pos] != '"':
                if first:
                    # {'a':1} → the single-quote case is contractual @1
                    raise self.error("expected key string", self.pos)
                raise self.error("mismatched closing bracket or trailing comma", self.pos)
            key = self.parse_string()
            self.skip_ws()
            if self.at_end():
                raise self.error("unclosed or truncated input", self.pos)
            if self.text[self.pos] != ":":
                raise self.error(f"expected colon after object key, got {self.text[self.pos]!r}", self.pos)
            self.pos += 1  # consume colon
            self.skip_ws()
            # duplicate position is contractual: first char of the dup key's
            # VALUE (after colon + whitespace) — {"a":1,"a":2} → @11.
            if key in obj:
                raise self.error(f'duplicate key "{key}"', self.pos)
            obj[key] = self.parse_value()
            first = False
            self.skip_ws()
            if self.at_end():
                raise self.error("unclosed or truncated input", self.pos)
            ch = self.text[self.pos]
            if ch == "}":
                self.pos += 1
                self.apply_rfc7807(obj)
                return obj
            if ch == "]":
                raise self.error("mismatched closing bracket or trailing comma", self.pos)
            if ch != ",":
                raise self.error(f"expected comma or closing brace, got {ch!r}", self.pos)
            self.pos += 1  # consume comma
            self.skip_ws()
            if not self.at_end() and self.text[self.pos] in "}]":
                raise self.error("mismatched closing bracket or trailing comma", self.pos)

    @staticmethod
    def apply_rfc7807(obj: dict) -> None:
        """spec §7 — exactly one integer exception, shape-scoped never
        key-scoped: object carries type/title/detail as STRINGS → an integer
        `status` stays number-typed (RFC7807StatusInt). Anywhere else the
        same integer is bigint-typed (plain int). Never extended to other
        keys, other objects, or caller options."""
        if (
            isinstance(obj.get("type"), str)
            and isinstance(obj.get("title"), str)
            and isinstance(obj.get("detail"), str)
        ):
            status = obj.get("status")
            if type(status) is int:  # exact type — bool excluded by type() check
                obj["status"] = RFC7807StatusInt(status)


def loads(text: str):
    """Parse ext-json wire text strictly (spec §4, §6). Raises ExtJsonError
    carrying the contractual error taxonomy on any violation."""
    return _Parser(text).parse()
