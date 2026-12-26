"""field_validation — entity-level wire validation (python port of
primebrick-v3-core/src/field-validation.ts checkEntityFields).

The pair-atomicity wave (W-IANA) port scope — honest, evidence-based:
every rule implemented here is backed by facts the python served meta
already emits today (nullable, db_default, managed, audited, uid,
datetime_iana_toggle). The shape of the function IS the reference: rules
land in the same order, grow by addition, never by redesign.

LEDGERED FRONTIER (not ported in this wave, explicit):
  - checkFieldValue type coherence — the value-level rulebook (datetime
    parsing, closed vocabularies, badge values…): the python served meta
    does not carry those rule facts yet; its own wave owns it.
  - `immutable` on update — python has no immutable column binding at all
    (authoring-level absence): the rule could never fire honestly.
  - `write_once` update-with-existing — structurally present in the
    reference for the FE zod binding; no python consumer passes `existing`
    today, and the physical freeze enforcement lives in the write path
    (W-WMODE) untouched. The parameter exists for signature parity; the
    rule activates with its first consumer.

Presence semantics are the reference contract verbatim: KEY presence
(the `in` operator), never value-nullness — a null-travelling key is a
present key.
"""

from __future__ import annotations

from typing import Any, Mapping

__all__ = ["check_entity_fields", "field_issue"]


def field_issue(path: str, code: str, message: str) -> dict[str, str]:
    """One wire-validation issue — the plain-dict shape the SDK serializes
    into ValidationError.extra.issues (path/code/message, never more)."""
    return {"path": path, "code": code, "message": message}


def check_entity_fields(
    meta: Mapping[str, Any],
    entity: Mapping[str, Any],
    *,
    partial: bool = False,
    existing: Mapping[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Validate a wire entity object against `meta.columns` — mirror of
    checkEntityFields (field-validation.ts:790-866).

    Required = `nullable is False` AND client-writable: `audited` columns,
    `meta.uid` (server-generated identity), `managed` columns (server-filled
    keys), `kind calculated/virtual` (server-computed read projections),
    seq-bound and db_default columns (the write completes by construction)
    are system-managed — an absent one is NOT a violation. A PRESENT empty
    value still fails `nullable is False` — clients must not send managed
    fields at all. Unknown entity keys are ignored — system columns
    (`uuid`, `version`) need no column.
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
        value = entity[key]
        if value is None or value == "":
            if col.get("nullable") is False:
                out.append(field_issue(key, "required", "app.common.validation.required"))
            continue
        # value-level coherence (checkFieldValue) — ledgered frontier, see
        # module docstring: lands with its own wave, never silently half-here.

    # ── `@IanaOf` pair atomicity — the instant+zone pair is ONE logical
    #    field: any write carrying exactly ONE of the two columns is a
    #    malformed write of that field, on create and update alike.
    #    Presence-based and stateless — the pair either travels together
    #    or not at all (both-null is a coherent write; one-absent never
    #    is). The pairing fact lives on the INSTANT column's meta
    #    (`datetime_iana_toggle.record_iana_field`); the issue lands on
    #    the MISSING partner so the writer learns what to add, not what
    #    to remove. (field-validation.ts:846-865 verbatim)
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
