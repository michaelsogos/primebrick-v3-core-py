"""numeric_kind — the single kind-resolution mapping for numeric columns
(python port of primebrick-v3-core/src/numeric-kind.ts, verbatim semantics).

Consumed by the field-validation numeric gate — ONE mapping for every
surface so a column can never validate as `number` on the form and
`decimal` on the wire.

Kinds:
  - "bigint"  — int8 semantics: integer digits only.
  - "number"  — IEEE-double semantics (float/int4/int2/real).
  - "decimal" — exact base-10; pg `numeric` and `format:"money"` land here.
    The python port compares through stdlib decimal.Decimal — the exactness
    the reference reaches through @primebrick/decimal is native here.

`pg_type` vocabulary: canonical pg names (`int2`/`int4`/`int8`/`float4`/
`float8`/`numeric`, possibly parameterized `numeric(p,s)`) AND standard SQL
spellings (`smallint`/`integer`/`bigint`/`real`/`double precision`/
`decimal`) fold onto the same kind — the match is prefix-based so
parameterized spellings resolve too.

Returns None for non-numeric columns — callers gate on it instead of
re-deriving the predicate.
"""

from __future__ import annotations

from typing import Any, Mapping

__all__ = ["numeric_kind_of"]

DECIMAL_PG = frozenset(("numeric", "decimal"))
BIGINT_PG = frozenset(("int8", "bigint"))
NUMBER_PG = frozenset((
    "int2", "int4", "float4", "float8",
    "smallint", "integer", "int", "real", "double precision",
))


def _pg_base(pg: str | None) -> str:
    """Base-name matcher — strips `(...)` parameters, lowercase."""
    return (pg or "").strip().lower().split("(", 1)[0]


def numeric_kind_of(col: Mapping[str, Any]) -> str | None:
    pg = _pg_base(col.get("pg_type"))
    if col.get("format") == "money" or pg in DECIMAL_PG:
        return "decimal"
    if pg in BIGINT_PG or col.get("type") == "ref_count":
        return "bigint"
    if col.get("format") == "number" or col.get("type") == "number" or pg in NUMBER_PG:
        return "number"
    return None
