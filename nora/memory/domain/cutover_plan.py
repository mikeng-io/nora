"""Pure domain helpers for streaming cutover graph import.

Handles social-copy pairing, derived pointer/edge agreement checks, missing-evidence
tombstone construction, surgical history-image translation, unworked-stimulus classification,
and per-rule count aggregation without any SQL or framework dependency.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from nora.domain.graph_stimuli import EmissionPolicy
from nora.memory.domain.cutover_rules import (
    SHARED_NON_ID_PLANES,
    GraphImportError,
    GraphImportReport,
    TableImportCount,
    TombstoneRecord,
    UnworkedStimulusCount,
    aggregate_rule_counts,
    translate_row_references,
)
from nora.memory.domain.wake import WakePolicy

Row = Mapping[str, Any]

_EXCLUDED_SOCIAL_NATIVE: frozenset[str] = (
    SHARED_NON_ID_PLANES
    | {"id", "graph_id", "replaces", "occurred_at", "asserted_at", "valid_from", "valid_to"}
)


def canonical_scalar(value: Any) -> Any:
    """Normalize UUIDs and nested structures for deterministic key comparisons."""
    if isinstance(value, (list, tuple)):
        return tuple(canonical_scalar(v) for v in value)
    if isinstance(value, Mapping):
        return tuple(sorted((str(k), canonical_scalar(v)) for k, v in value.items()))
    if isinstance(value, UUID):
        return str(value)
    return value


def normalize_row_key(key: Mapping[str, Any]) -> dict[str, Any]:
    """Return a JSON-serializable row key dictionary matching `row_history.row_key`."""
    return {k: str(v) if isinstance(v, UUID) else v for k, v in key.items()}


def row_key_json(row: Row, columns: tuple[str, ...]) -> str:
    """Serialize a row's history key columns into canonical JSON text."""
    return json.dumps(
        normalize_row_key({col: row[col] for col in columns}),
        sort_keys=True,
        separators=(",", ":"),
    )


def social_pairing_key(table: str, row: Row) -> tuple[Any, ...]:
    """Build the native-content pairing key for a multi-unit social copy row."""
    if table == "social_item":
        return (row["unit"], row["network"], row["item_id"])
    cols = sorted(k for k in row if k not in _EXCLUDED_SOCIAL_NATIVE)
    return (row["unit"], *(canonical_scalar(row[col]) for col in cols))


def pair_social_candidates(
    table: str,
    source_rows: Sequence[Row],
    target_rows: Sequence[Row],
) -> dict[tuple[str, str], str]:
    """Pair unmatched source social rows against candidate target rows; refuse ambiguity."""
    translations: dict[tuple[str, str], str] = {}
    ambiguous: list[str] = []
    src_by_key: dict[tuple[Any, ...], list[Row]] = defaultdict(list)
    tgt_by_key: dict[tuple[Any, ...], list[Row]] = defaultdict(list)
    for row in source_rows:
        src_by_key[social_pairing_key(table, row)].append(row)
    for row in target_rows:
        tgt_by_key[social_pairing_key(table, row)].append(row)
    for row in source_rows:
        key = social_pairing_key(table, row)
        src_group = src_by_key[key]
        tgt_group = tgt_by_key.get(key, [])
        if not tgt_group:
            continue
        if len(src_group) != 1 or len(tgt_group) != 1:
            ambiguous.append(f"{table}:{row['unit']}:{row['graph_id']}")
            continue
        tgt_gid = tgt_group[0]["graph_id"]
        if tgt_gid != row["graph_id"]:
            translations[(row["unit"], row["graph_id"])] = tgt_gid
    if ambiguous:
        raise GraphImportError(
            "ambiguous_social_pair",
            f"non-unique social copy pairing for {len(ambiguous)} row(s)",
            details=tuple(sorted(ambiguous)),
        )
    return translations


def check_derived_entity_match(src_row: Row, tgt_row: Row) -> None:
    """Verify a colliding entity row is an identical computed pointer; refuse otherwise."""
    if (
        src_row["pointer_kind"] is None
        or tgt_row["pointer_kind"] is None
        or (
            src_row["pointer_kind"],
            src_row["pointer_ref"],
            src_row["source_ref_kind"],
            src_row["source_ref_value"],
            src_row["state"],
        )
        != (
            tgt_row["pointer_kind"],
            tgt_row["pointer_ref"],
            tgt_row["source_ref_kind"],
            tgt_row["source_ref_value"],
            tgt_row["state"],
        )
    ):
        unit, eid = src_row["unit"], src_row["id"]
        raise GraphImportError(
            "derived_conflict",
            f"pointer entity {(unit, eid)!r} disagrees between source and target",
            details=(f"entity:{unit}:{eid}",),
        )


def check_derived_edge_match(src_row: Row, tgt_row: Row) -> None:
    """Verify a colliding edge row is an identical computed `about` edge; refuse otherwise."""
    if (
        src_row["type"] != "about"
        or tgt_row["type"] != "about"
        or src_row["basis"] != "computed"
        or tgt_row["basis"] != "computed"
        or (src_row["src_id"], src_row["dst_id"], src_row["state"])
        != (tgt_row["src_id"], tgt_row["dst_id"], tgt_row["state"])
    ):
        unit, eid = src_row["unit"], src_row["id"]
        raise GraphImportError(
            "derived_conflict",
            f"derived edge {(unit, eid)!r} disagrees between source and target",
            details=(f"edge:{unit}:{eid}",),
        )


def make_missing_evidence_tombstone(
    unit: str,
    ref: str,
    src_reg: Row,
    digest: str | None,
    occurred_at: datetime | None,
    import_now: datetime,
) -> tuple[dict[str, Any], TombstoneRecord]:
    """Construct a target registry tombstone row for evidence absent from target."""
    src_table = src_reg["table_name"] or ""
    content_hash = digest or hashlib.sha256(ref.encode("utf-8")).hexdigest()
    reg_row = {
        "id": ref,
        "unit": unit,
        "kind": src_reg["kind"],
        "state": "tombstoned",
        "registered_at": src_reg["registered_at"],
        "content_hash": content_hash,
        "tombstoned_at": import_now,
        "occurred_at": occurred_at if occurred_at is not None else src_reg["occurred_at"],
        "table_name": src_table,
    }
    return reg_row, TombstoneRecord(unit, ref, src_table, "missing_in_target")


def registry_image(row: Mapping[str, Any]) -> dict[str, Any]:
    """Format a registry row as a `row_history.image` JSON dictionary."""
    return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in row.items()}


def translate_history_image(
    table: str,
    image: Mapping[str, Any],
    new_key: Mapping[str, Any],
    unit_map: Mapping[str, str],
) -> dict[str, Any]:
    """Translate only typed graph-ID references inside a `row_history.image` snapshot."""
    if not unit_map:
        return dict(image)
    if table == "registry":
        out = dict(image)
        out["id"] = new_key["id"]
        return out
    out, _ = translate_row_references(table, image, unit_map)
    if table == "edge" and isinstance(out.get("id"), str) and out["id"] in unit_map:
        out["id"] = unit_map[out["id"]]
    return out


def classify_unworked_stimuli(
    rows: Sequence[tuple[str, str, bool, str, str | None, str | None, int]],
    *,
    wake_policy: WakePolicy | None = None,
    emission: EmissionPolicy | None = None,
) -> tuple[UnworkedStimulusCount, ...]:
    """Roll SQL unworked-stimulus buckets into per-(unit, month) counts with breakdown."""
    totals: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0, 0])
    active_emission = (
        wake_policy.emission if wake_policy is not None else (emission or EmissionPolicy())
    )
    for unit, month, revoked_or_tombstoned, source, platform, event_kind, total in rows:
        bucket = totals[(unit, month)]
        bucket[0] += total
        if revoked_or_tombstoned:
            bucket[1] += total
            continue
        if wake_policy is not None:
            is_suppressed = (
                wake_policy.emission.suppresses(source, platform, event_kind)
                or wake_policy.rule_for(source, platform, event_kind)[1].disposition == "ride_along"
            )
        else:
            is_suppressed = (
                active_emission.suppresses(source, platform, event_kind)
                or active_emission.disposition(source, platform, event_kind) == "ride_along"
            )
        if is_suppressed:
            bucket[2] += total
    return tuple(
        UnworkedStimulusCount(
            unit=unit,
            month=month,
            count=vals[0],
            revoked_or_tombstoned=vals[1],
            suppressed=vals[2],
        )
        for (unit, month), vals in sorted(totals.items())
    )


def build_import_report(
    table_counts: Mapping[str, TableImportCount],
    *,
    translated_references: int,
    social_translations: Mapping[tuple[str, str], str],
    tombstones: Sequence[TombstoneRecord],
    history_rows_imported: int,
    unworked_stimuli: tuple[UnworkedStimulusCount, ...],
) -> GraphImportReport:
    """Assemble the final `GraphImportReport` with aggregated per-rule totals."""
    counts = dict(table_counts)
    return GraphImportReport(
        table_counts=counts,
        rule_counts=aggregate_rule_counts(counts),
        translated_references=translated_references,
        social_translations=dict(social_translations),
        tombstones=tuple(tombstones),
        history_rows_imported=history_rows_imported,
        unworked_stimuli=unworked_stimuli,
    )
