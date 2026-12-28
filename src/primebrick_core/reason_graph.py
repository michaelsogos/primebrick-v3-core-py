"""reason_graph — python port of the fabric reason-graph evaluation engine
(primebrick-v3-core/src/reason-graph.ts), the ONE pure contract shared by the
FE merged-dialog decision and the write-path enforcement.

A reason-bound column auto-derives a graph whose ROWS ARE the graph: the
engine never builds a graph object — it evaluates the rows directly in
`sort` order (sort IS the precedence), short-circuits at the first active
row whose condition matches the destination record, and always terminates
in a defined default (switch-inspired: a null condition is the
user-configurable catch-all; no match at all is the implicit null default,
so a freshly deployed empty graph breaks nothing).

Environment-neutral, no I/O: callers pass the rows and the destination
record; the vocabulary rows are passed in as active uuid lists so the
engine stays pure and identical on both sides of the wire.

Verdict shapes (plain dicts — the python mirror of the TS discriminated
union, kind-first exactly like the reference wire shapes):
  {"kind": "none"}                      — no reason asked nor written
  {"kind": "fixed", "reason": uuid}     — written point-blank, no dialog
  {"kind": "ask", "options": [uuid…]}   — the dialog offers exactly these
"""


def _is_nullish(v):
    return v is None


def evaluate_condition(cond, record):
    """The per-operator predicate. SQL-honest null semantics: a nullish
    field value only matches the null-test operators — every comparison
    against null is unknown, hence false. IS NULL/IS NOT NULL take no value."""
    v = record.get(cond.get("field"))
    op = cond.get("op")
    if op == "IS NULL":
        return _is_nullish(v)
    if op == "IS NOT NULL":
        return not _is_nullish(v)
    if _is_nullish(v):
        return False
    cv = cond.get("value")
    if op == "=":
        return v == cv
    if op == "!=":
        return v != cv
    if op == ">":
        return v > cv if isinstance(v, (int, float)) and isinstance(cv, (int, float)) else str(v) > str(cv)
    if op == "<":
        return v < cv if isinstance(v, (int, float)) and isinstance(cv, (int, float)) else str(v) < str(cv)
    if op == ">=":
        return v >= cv if isinstance(v, (int, float)) and isinstance(cv, (int, float)) else str(v) >= str(cv)
    if op == "<=":
        return v <= cv if isinstance(v, (int, float)) and isinstance(cv, (int, float)) else str(v) <= str(cv)
    if op == "contains":
        return str(cv) in str(v)
    if op == "startsWith":
        return str(v).startswith(str(cv))
    if op == "endsWith":
        return str(v).endswith(str(cv))
    if op == "BETWEEN":
        if not isinstance(cv, dict):
            return False
        start, end = cv.get("start"), cv.get("end")
        numeric = isinstance(v, (int, float)) and isinstance(start, (int, float)) and isinstance(end, (int, float))
        if numeric:
            return v >= start and v <= end
        return str(v) >= str(start) and str(v) <= str(end)
    return False


def match_reason_graph_row(rows, record):
    """First-match row selection: active rows only (soft-deleted rows are
    inert — they never protect nor match), walked in `sort` order,
    short-circuit at the first whose condition matches — a null condition
    matches everything (the catch-all). Returns None when nothing matches
    (the implicit default)."""
    active = sorted((r for r in rows if _is_nullish(r.get("deleted_at"))), key=lambda r: r.get("sort") or 0)
    for row in active:
        if row.get("condition") is None or evaluate_condition(row["condition"], record):
            return row
    return None


def resolve_reason_verdict(matched, active_reason_uuids):
    """The verdict for a matched row given the ACTIVE vocabulary uuids.
    Anti-deadlock fallback: an ask whose effective option set is empty
    degrades to none — unreachable through validated writes (orphan
    protection keeps every wired path fed), but a path restored after its
    reasons were deleted can land here, and the protected operation must
    never deadlock because of it."""
    if not matched:
        return {"kind": "none"}
    value = matched.get("value") or {}
    kind = value.get("kind")
    if kind == "none":
        return {"kind": "none"}
    if kind == "fixed":
        return {"kind": "fixed", "reason": value.get("reason")}
    if kind == "subset":
        options = [u for u in (value.get("reasons") or []) if u in active_reason_uuids]
        return {"kind": "ask", "options": options} if len(options) > 0 else {"kind": "none"}
    if kind == "all":
        options = list(active_reason_uuids)
        return {"kind": "ask", "options": options} if len(options) > 0 else {"kind": "none"}
    return {"kind": "none"}
