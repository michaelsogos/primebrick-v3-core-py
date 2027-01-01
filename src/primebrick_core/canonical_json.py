"""canonical_json — python port of the platform canonical JSON byte contract.

Contract measured by primebrick-v3-fabric-spec golden/canonical-json
(spec/canonical-json.md): the stable serialization every platform signature
is computed over — migration manifests, brick certification, service payload
proofs. Byte-exactness against the TypeScript reference is the whole point:
a single divergent byte and every cross-language verification fails silently.

The four hard rules (each pinned by golden vectors):

1. Object keys sort in UTF-16 CODE UNIT order — javascript sort() semantics,
   NOT unicode codepoint order (python sorted() default). They diverge on
   astral-plane keys: a key whose first UTF-16 unit is a high surrogate
   (0xD800-0xDFFF) sorts BEFORE BMP characters above 0xDFFF, while in
   codepoint order every astral character sorts after ALL BMP. Encoding the
   key as utf-16-be bytes and comparing bytes gives exactly the unit order.

2. Integers emit decimal digits — python has one unbounded integer type, so
   the TS bigint/number coherence (same integer, same bytes either way) is
   free by construction. bool is NOT an integer here (checked first — bool
   subclasses int in python, the classic trap).

3. Numbers (float) format with ECMAScript Number→String semantics, never
   python repr() formatting:
     - integer-valued floats lose the fraction (5.0 → "5")
     - decimal notation for 1e-6 < |x| < 1e21 — 0.000001 → "0.000001"
       (python repr writes "1e-06"), 1e20 → "100000000000000000000"
     - exponent notation outside: "1e-7" (python: "1e-07"), "1e+21" —
       exponent never zero-padded, sign always present
     - the significant digits are the shortest round-trip sequence — python
       repr and ECMA agree on those digits by construction of both
       algorithms; only the FORMATTING differs, and that is re-rendered here
     - NaN/Infinity emit "null" (JSON.stringify semantics); negative zero
       emits "0"

4. Strings escape per JSON.stringify (ECMA): only `"` `\\` and control
   characters below 0x20 — with the shorthands \\b \\t \\n \\f \\r where they
   exist, \\u00XX otherwise — never non-ASCII (output stays raw UTF-8 when
   encoded), never the forward slash, never python's ensure_ascii escaping.

Non-string dict keys are outside the JSON domain and fail closed — silent
coercion would corrupt signatures.
"""

from __future__ import annotations

import math

_SHORTHANDS = {
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


def _escape_string(value: str) -> str:
    out: list[str] = ['"']
    for ch in value:
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch in _SHORTHANDS:
            out.append(_SHORTHANDS[ch])
        elif ord(ch) < 0x20:
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _utf16_sort_key(value: str) -> bytes:
    # utf-16-be bytes compare exactly like the sequence of code units —
    # big-endian byte order preserves unit magnitude ordering byte-wise.
    # surrogatepass lets lone surrogates encode (they exist in JS strings).
    return value.encode("utf-16-be", "surrogatepass")


def _split_shortest_digits(value: float) -> tuple[str, str, int]:
    """Decompose a finite nonzero float into (sign, digits, exponent) where
    value = sign * digits[0].digits[1:] * 10^exponent and digits is the
    shortest round-trip sequence (no leading/trailing zeros beyond the
    significant representation). Uses python repr — shortest round-trip like
    ECMA — then re-parses; only the formatting differs between the two."""
    text = repr(abs(value))
    sign = "-" if math.copysign(1.0, value) < 0 else ""
    if "e" in text or "E" in text:
        mantissa, exp_text = text.lower().split("e")
        e = int(exp_text)
    else:
        mantissa, e = text, 0
    if "." in mantissa:
        int_part, frac_part = mantissa.split(".")
    else:
        int_part, frac_part = mantissa, ""
    digits = int_part + frac_part
    # value = int(digits) x 10^shift — the shift bookkeeping is exact:
    shift = e - len(frac_part)
    # leading zeros carry no magnitude — stripping them never moves the shift
    digits = digits.lstrip("0")
    # trailing zeros are significant-position noise: every stripped zero
    # RAISES the shift by one (50 x 10^-1 is 5 x 10^0)
    stripped = digits.rstrip("0")
    shift += len(digits) - len(stripped)
    digits = stripped or "0"
    # normalized scientific form: value = digits[0].digits[1:] x 10^point_exp
    point_exp = (len(digits) - 1) + shift
    return sign, digits, point_exp


def _format_number_ecma(value: float) -> str:
    if math.isnan(value) or math.isinf(value):
        return "null"  # JSON.stringify semantics — never a number
    if value == 0:
        return "0"  # negative zero included — ECMA emits "0" for -0
    sign, digits, point_exp = _split_shortest_digits(value)
    k = len(digits)  # significant digit count
    n = point_exp + 1  # ECMA's n: position such that value = digits-as-integer * 10^(n-k)
    body: str
    if k <= n <= 21:
        # integer notation: digits followed by n-k zeros
        body = digits + "0" * (n - k)
    elif 0 < n <= 21:
        # decimal notation: point inserted n places from the left
        body = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        # small decimal notation: 0.000ddd
        body = "0." + "0" * (-n) + digits
    else:
        # exponent notation — exponent is n-1, sign always present, no padding
        if k == 1:
            mantissa = digits
        else:
            mantissa = digits[0] + "." + digits[1:]
        exponent = n - 1
        body = f"{mantissa}e{'+' if exponent >= 0 else '-'}{abs(exponent)}"
    return sign + body


def canonical_json(value) -> str:
    """Byte-exact port of the reference canonicalJson — see module docstring."""
    # bool before int — python bool subclasses int, the classic trap
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _format_number_ecma(value)
    if isinstance(value, str):
        return _escape_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    if isinstance(value, dict):
        keys: list[str] = []
        for key in value.keys():
            if not isinstance(key, str):
                raise TypeError(
                    "canonical-json: non-string object key outside the JSON domain — refusing to serialize"
                )
            keys.append(key)
        keys.sort(key=_utf16_sort_key)
        return "{" + ",".join(_escape_string(key) + ":" + canonical_json(value[key]) for key in keys) + "}"
    raise TypeError(f"canonical-json: unsupported type {type(value).__name__} outside the JSON domain")
