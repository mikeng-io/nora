"""Pure planning for cutover graph import: social pairing, merges, tombstones and history.

Operates on in-memory row snapshots read from the finished copy and the registered production
copy, producing a validated insert plan or raising `GraphImportError` before any write occurs.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from nora.memory.domain.cutover_rules import (
    AUDIT_IF_NAMED_TABLES,
    COPY_TABLES,
    GRAPH_ID_OWNERS,
    IMPORT_INSERT_ORDER,
    NOT_COPIED_TABLES,
    PRODUCTION_TABLES,
    REBUILD_TABLES,
    SHARED_NON_ID_PLANES,
    SOCIAL_TRANSLATION_TABLES,
    TABLE_RULES,
    GraphImportError,
    GraphImportReport,
    TableImportCount,
    TombstoneReason,
    TombstoneRecord,
    UnworkedStimulusCount,
    aggregate_rule_counts,
    extract_references,
    is_rebuilt_edge,
    item_about_edge_id,
    translate_json_value,
    translate_row_references,
)

Row = Mapping[str, Any]

_EXCLUDED_SOCIAL_NATIVE: frozenset[str] = (
    SHARED_NON_ID_PLANES
    | {"id", "graph_id", "replaces", "occurred_at", "asserted_at", "valid_from", "valid_to"}
)


@dataclass(frozen=True, slots=True)
class SourceSnapshot:
    registry: Mapping[tuple[str, str], Row]
    rows: Mapping[str, Sequence[Row]]
    social_rows: Mapping[str, Sequence[Row]]
    history: Sequence[Row]
    source_only_counts: Mapping[str, int]
    skipped_counts: Mapping[str, int]
    missing_evidence: Mapping[tuple[str, str], tuple[str, datetime | None]]


@dataclass(frozen=True, slots=True)
class TargetSnapshot:
    registry: Mapping[tuple[str, str], Row]
    entities: Mapping[tuple[str, str], Row]
    edges: Mapping[tuple[str, str], Row]
    social_rows: Mapping[str, Sequence[Row]]
    existing_pks: Mapping[str, frozenset[tuple[Any, ...]]]
    audit_existing: Mapping[str, Mapping[Any, tuple[str | None, str | None]]]


@dataclass(frozen=True, slots=True)
class HistoryPlanEntry:
    source_id: int | None
    source_superseded_by: int | None
    table_name: str
    row_key: dict[str, Any]
    op: str
    image: dict[str, Any]
    recorded_at: datetime
    superseded_at: datetime | None
    tombstone_closes: int | None = None


@dataclass(frozen=True, slots=True)
class ImportPlan:
    registry_inserts: tuple[dict[str, Any], ...]
    table_inserts: Mapping[str, tuple[dict[str, Any], ...]]
    history_entries: tuple[HistoryPlanEntry, ...]
    report: GraphImportReport


def _canonical_scalar(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        return tuple(_canonical_scalar(v) for v in value)
    if isinstance(value, Mapping):
        return tuple(sorted((str(k), _canonical_scalar(v)) for k, v in value.items()))
    if isinstance(value, UUID):
        return str(value)
    return value


def _social_pairing_key(table: str, row: Row) -> tuple[Any, ...]:
    if table == "social_item":
        return (row["unit"], row["network"], row["item_id"])
    cols = sorted(k for k in row if k not in _EXCLUDED_SOCIAL_NATIVE)
    return (row["unit"], *(_canonical_scalar(row[col]) for col in cols))


def pair_social_copies(
    source_social: Mapping[str, Sequence[Row]],
    target_social: Mapping[str, Sequence[Row]],
    source_edges: Sequence[Row],
) -> dict[tuple[str, str], str]:
    """Map `(unit, src_graph_id) -> tgt_graph_id` for social copies and `item-about:` edges."""
    translations: dict[tuple[str, str], str] = {}
    ambiguous: list[str] = []
    for table in SOCIAL_TRANSLATION_TABLES:
        src_rows = [r for r in source_social.get(table, ()) if r.get("unit") and r.get("graph_id")]
        tgt_rows = [r for r in target_social.get(table, ()) if r.get("unit") and r.get("graph_id")]
        tgt_by_gid = {(r["unit"], r["graph_id"]) for r in tgt_rows}
        src_by_key: dict[tuple[Any, ...], list[Row]] = defaultdict(list)
        tgt_by_key: dict[tuple[Any, ...], list[Row]] = defaultdict(list)
        for row in src_rows:
            src_by_key[_social_pairing_key(table, row)].append(row)
        for row in tgt_rows:
            tgt_by_key[_social_pairing_key(table, row)].append(row)
        for row in src_rows:
            uid = (row["unit"], row["graph_id"])
            if uid in tgt_by_gid:
                continue
            key = _social_pairing_key(table, row)
            src_group = src_by_key[key]
            tgt_group = tgt_by_key.get(key, [])
            if not tgt_group:
                continue
            if len(src_group) != 1 or len(tgt_group) != 1:
                ambiguous.append(f"{table}:{row['unit']}:{row['graph_id']}")
                continue
            tgt_gid = tgt_group[0]["graph_id"]
            if tgt_gid != row["graph_id"]:
                translations[uid] = tgt_gid
    if ambiguous:
        raise GraphImportError(
            "ambiguous_social_pair",
            f"non-unique social copy pairing for {len(ambiguous)} row(s)",
            details=tuple(sorted(ambiguous)),
        )
    for edge in source_edges:
        edge_id = edge.get("id")
        if (
            isinstance(edge_id, str)
            and edge_id.startswith("item-about:")
            and edge.get("type") == "about"
            and edge.get("basis") == "computed"
            and edge.get("writer") == "SqlCognitiveGraph"
        ):
            unit = edge["unit"]
            new_src = translations.get((unit, edge["src_id"]))
            if new_src is not None:
                new_edge_id = item_about_edge_id(new_src, edge["dst_id"])
                if new_edge_id != edge_id:
                    translations[(unit, edge_id)] = new_edge_id
    return translations


def _by_unit_map(translations: Mapping[tuple[str, str], str]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = defaultdict(dict)
    for (unit, old_id), new_id in translations.items():
        out[unit][old_id] = new_id
    return out


def _normalize_row_key(key: Mapping[str, Any]) -> dict[str, Any]:
    return {k: str(v) if isinstance(v, UUID) else v for k, v in key.items()}


def _row_key_token(table: str, key: Mapping[str, Any]) -> tuple[str, str]:
    return table, json.dumps(_normalize_row_key(key), sort_keys=True, separators=(",", ":"))


def _history_key(row: Row, columns: tuple[str, ...]) -> dict[str, Any]:
    return _normalize_row_key({col: row[col] for col in columns})


def _plan_copy_and_merge(
    source: SourceSnapshot,
    target: TargetSnapshot,
    by_unit: Mapping[str, Mapping[str, str]],
    pk_columns: Mapping[str, tuple[str, ...]],
) -> tuple[
    dict[str, list[tuple[dict[str, Any], Row]]],
    dict[str, TableImportCount],
    int,
]:
    inserts: dict[str, list[tuple[dict[str, Any], Row]]] = {
        name: [] for name in IMPORT_INSERT_ORDER
    }
    counts: dict[str, TableImportCount] = {}
    translated_total = 0

    for table in sorted(COPY_TABLES):
        existing = target.existing_pks.get(table, frozenset())
        pks = pk_columns[table]
        rows = source.rows.get(table, ())
        for orig in rows:
            unit_map = by_unit.get(orig.get("unit", ""), {})
            row, delta = translate_row_references(table, orig, unit_map)
            translated_total += delta
            pk_val = tuple(_canonical_scalar(row[c]) for c in pks)
            if pk_val in existing:
                raise GraphImportError(
                    "target_conflict",
                    f"target already holds {table} row {pk_val!r}",
                    details=(f"{table}:{pk_val!r}",),
                )
            inserts[table].append((row, orig))
        counts[table] = TableImportCount(table, "copy", copied=len(inserts[table]))

    # entity (merge_derived)
    kept_entities = 0
    for orig in source.rows.get("entity", ()):
        unit = orig["unit"]
        row, delta = translate_row_references("entity", orig, by_unit.get(unit, {}))
        translated_total += delta
        key = (unit, row["id"])
        if key in target.entities:
            tgt = target.entities[key]
            if (
                row["pointer_kind"] is None
                or tgt["pointer_kind"] is None
                or (
                    row["pointer_kind"], row["pointer_ref"],
                    row["source_ref_kind"], row["source_ref_value"], row["state"],
                )
                != (
                    tgt["pointer_kind"], tgt["pointer_ref"],
                    tgt["source_ref_kind"], tgt["source_ref_value"], tgt["state"],
                )
            ):
                raise GraphImportError(
                    "derived_conflict",
                    f"pointer entity {key!r} disagrees between source and target",
                    details=(f"entity:{unit}:{row['id']}",),
                )
            kept_entities += 1
        else:
            inserts["entity"].append((row, orig))
    counts["entity"] = TableImportCount(
        "entity", "merge_derived", copied=len(inserts["entity"]), kept_target=kept_entities,
    )

    # edge (merge_derived + skip rebuilt edges)
    kept_edges = skipped_edges = 0
    for orig in source.rows.get("edge", ()):
        if is_rebuilt_edge(orig):
            skipped_edges += 1
            continue
        unit = orig["unit"]
        unit_map = by_unit.get(unit, {})
        row, delta = translate_row_references("edge", orig, unit_map)
        translated_total += delta
        if row["id"] in unit_map:
            row["id"] = unit_map[row["id"]]
            translated_total += 1
        key = (unit, row["id"])
        if key in target.edges:
            tgt = target.edges[key]
            if (
                row["type"] != "about"
                or tgt["type"] != "about"
                or row["basis"] != "computed"
                or tgt["basis"] != "computed"
                or (row["src_id"], row["dst_id"], row["state"])
                != (tgt["src_id"], tgt["dst_id"], tgt["state"])
            ):
                raise GraphImportError(
                    "derived_conflict",
                    f"derived edge {key!r} disagrees between source and target",
                    details=(f"edge:{unit}:{row['id']}",),
                )
            kept_edges += 1
        else:
            inserts["edge"].append((row, orig))
    counts["edge"] = TableImportCount(
        "edge", "merge_derived",
        copied=len(inserts["edge"]), kept_target=kept_edges, skipped=skipped_edges,
    )
    return inserts, counts, translated_total


def _select_named_audit_rows(
    source: SourceSnapshot,
    target: TargetSnapshot,
    inserts: dict[str, list[tuple[dict[str, Any], Row]]],
    counts: dict[str, TableImportCount],
    by_unit: Mapping[str, Mapping[str, str]],
    known_ids_by_unit: Mapping[str, frozenset[str]],
) -> int:
    referenced: set[tuple[str, str]] = set()
    for table, pairs in inserts.items():
        for row, _ in pairs:
            unit = row.get("unit")
            if not unit:
                continue
            for ref in extract_references(
                table, row, known_source_ids=known_ids_by_unit.get(unit, frozenset()),
            ):
                referenced.add((unit, ref))

    translated_total = 0
    selected_ids: dict[str, set[Any]] = {t: set() for t in AUDIT_IF_NAMED_TABLES}
    audit_by_gid: dict[str, dict[tuple[str, str], Row]] = {}
    for table in AUDIT_IF_NAMED_TABLES:
        audit_by_gid[table] = {
            (r["unit"], r["graph_id"]): r
            for r in source.rows.get(table, ())
            if r.get("unit") and r.get("graph_id")
        }

    changed = True
    while changed:
        changed = False
        for table in sorted(AUDIT_IF_NAMED_TABLES):
            existing = target.audit_existing.get(table, {})
            for uid, orig in audit_by_gid[table].items():
                row_pk = _canonical_scalar(orig["id"])
                if uid not in referenced or row_pk in selected_ids[table]:
                    continue
                if row_pk in existing:
                    if existing[row_pk] == uid:
                        selected_ids[table].add(row_pk)
                        continue
                    raise GraphImportError(
                        "target_conflict",
                        f"target already owns {table} row {row_pk!r} with different graph identity",
                        details=(f"{table}:{row_pk}",),
                    )
                unit = orig["unit"]
                row, delta = translate_row_references(table, orig, by_unit.get(unit, {}))
                translated_total += delta
                inserts[table].append((row, orig))
                selected_ids[table].add(row_pk)
                for ref in extract_references(
                    table, row, known_source_ids=known_ids_by_unit.get(unit, frozenset()),
                ):
                    if (unit, ref) not in referenced:
                        referenced.add((unit, ref))
                        changed = True

    for table in sorted(AUDIT_IF_NAMED_TABLES):
        total = len(source.rows.get(table, ()))
        copied = len(inserts[table])
        counts[table] = TableImportCount(
            table, "audit_if_named", copied=copied, skipped=total - copied,
        )
    return translated_total


def _plan_registry_and_tombstones(
    source: SourceSnapshot,
    target: TargetSnapshot,
    inserts: Mapping[str, Sequence[tuple[dict[str, Any], Row]]],
    known_ids_by_unit: Mapping[str, frozenset[str]],
    import_now: datetime,
) -> tuple[
    list[tuple[dict[str, Any], tuple[str, str]]],
    list[TombstoneRecord],
    dict[tuple[str, str], dict[str, Any]],
]:
    registry_inserts: dict[tuple[str, str], tuple[dict[str, Any], tuple[str, str]]] = {}
    tombstones: list[TombstoneRecord] = []
    new_tombstones: dict[tuple[str, str], dict[str, Any]] = {}

    for table, pairs in inserts.items():
        owner_col = GRAPH_ID_OWNERS.get(table)
        if owner_col is None:
            continue
        for row, orig in pairs:
            unit = row.get("unit")
            gid = row.get(owner_col)
            if not unit or not gid:
                continue
            orig_gid = orig[owner_col]
            src_reg = source.registry.get((unit, orig_gid))
            if src_reg is None:
                raise GraphImportError(
                    "unresolved_reference",
                    f"copied {table} row ({unit}, {orig_gid}) has no registry entry in source",
                    details=(f"{table}:{unit}:{orig_gid}",),
                )
            if (unit, gid) in target.registry:
                raise GraphImportError(
                    "target_conflict",
                    f"target registry already holds ({unit}, {gid}) for {table}",
                    details=(f"registry:{unit}:{gid}",),
                )
            reg_row = dict(src_reg)
            reg_row["id"] = gid
            registry_inserts[(unit, gid)] = (reg_row, (unit, orig_gid))
            if reg_row["state"] == "tombstoned":
                tombstones.append(TombstoneRecord(
                    unit, gid, reg_row["table_name"] or table, "source_tombstone",
                ))

    known_target = set(target.registry) | set(registry_inserts)
    unresolved: list[str] = []

    for table, pairs in inserts.items():
        for row, _ in pairs:
            unit = row.get("unit")
            if not unit:
                continue
            for ref in extract_references(
                table, row, known_source_ids=known_ids_by_unit.get(unit, frozenset()),
            ):
                key = (unit, ref)
                if key in known_target:
                    continue
                src_reg = source.registry.get(key)
                if src_reg is None:
                    unresolved.append(f"{table}:{unit}:{ref}")
                    continue
                if src_reg["state"] == "tombstoned":
                    reg_row = dict(src_reg)
                    registry_inserts[key] = (reg_row, key)
                    known_target.add(key)
                    tombstones.append(TombstoneRecord(
                        unit, ref, reg_row["table_name"] or "", "source_tombstone",
                    ))
                    continue
                src_table = src_reg["table_name"] or ""
                src_rule = TABLE_RULES.get(src_table)
                if src_rule in {"production", "rebuild"}:
                    reason: TombstoneReason = (
                        "missing_in_target" if src_rule == "production" else "pending_rebuild"
                    )
                    fallback_hash = hashlib.sha256(ref.encode("utf-8")).hexdigest()
                    digest, occurred_at = source.missing_evidence.get(
                        key, (fallback_hash, src_reg["occurred_at"]),
                    )
                    reg_row = {
                        "id": ref,
                        "unit": unit,
                        "kind": src_reg["kind"],
                        "state": "tombstoned",
                        "registered_at": src_reg["registered_at"],
                        "content_hash": digest,
                        "tombstoned_at": import_now,
                        "occurred_at": occurred_at,
                        "table_name": src_table,
                    }
                    registry_inserts[key] = (reg_row, key)
                    known_target.add(key)
                    new_tombstones[key] = reg_row
                    tombstones.append(TombstoneRecord(unit, ref, src_table, reason))
                else:
                    unresolved.append(f"{table}:{unit}:{ref}")

    if unresolved:
        raise GraphImportError(
            "unresolved_reference",
            f"{len(unresolved)} unresolved graph reference(s)",
            details=tuple(sorted(set(unresolved))),
        )
    ordered = [registry_inserts[k] for k in sorted(registry_inserts)]
    return ordered, tombstones, new_tombstones


def _registry_image(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        k: v.isoformat() if isinstance(v, datetime) else v
        for k, v in row.items()
    }


def _plan_history(
    source: SourceSnapshot,
    inserts: Mapping[str, Sequence[tuple[dict[str, Any], Row]]],
    registry_inserts: Sequence[tuple[dict[str, Any], tuple[str, str]]],
    new_tombstones: Mapping[tuple[str, str], dict[str, Any]],
    by_unit: Mapping[str, Mapping[str, str]],
    history_tables: Mapping[str, tuple[str, ...]],
) -> list[HistoryPlanEntry]:
    wanted: dict[tuple[str, str], tuple[dict[str, Any], str]] = {}
    for table, pairs in inserts.items():
        key_cols = history_tables.get(table)
        if key_cols is None:
            continue
        for row, orig in pairs:
            orig_key = _history_key(orig, key_cols)
            new_key = _history_key(row, key_cols)
            wanted[_row_key_token(table, orig_key)] = (new_key, row.get("unit", ""))

    for reg_row, (orig_unit, orig_id) in registry_inserts:
        orig_key = {"id": orig_id, "unit": orig_unit}
        new_key = {"id": reg_row["id"], "unit": reg_row["unit"]}
        wanted[_row_key_token("registry", orig_key)] = (new_key, reg_row["unit"])

    selected: list[HistoryPlanEntry] = []
    open_reg_index: dict[tuple[str, str], int] = {}
    for h in sorted(source.history, key=lambda r: int(r["id"])):
        table = h["table_name"]
        token = _row_key_token(table, h["row_key"])
        if token not in wanted:
            continue
        new_key, unit = wanted[token]
        unit_map = by_unit.get(unit, {})
        image = dict(h["image"])
        if unit_map:
            if table == "registry":
                image["id"] = new_key["id"]
            else:
                image, _ = translate_row_references(table, image, unit_map)
                if table == "edge" and isinstance(image.get("id"), str) and image["id"] in unit_map:
                    image["id"] = unit_map[image["id"]]
                image, _ = translate_json_value(image, unit_map, translate_keys=False)
        entry = HistoryPlanEntry(
            source_id=int(h["id"]),
            source_superseded_by=(
                None if h["superseded_by"] is None else int(h["superseded_by"])
            ),
            table_name=table,
            row_key=new_key,
            op=h["op"],
            image=image,
            recorded_at=h["recorded_at"],
            superseded_at=h["superseded_at"],
        )
        if table == "registry" and entry.superseded_at is None:
            open_reg_index[(new_key["unit"], new_key["id"])] = len(selected)
        selected.append(entry)

    for key in sorted(new_tombstones):
        reg_row = new_tombstones[key]
        tombstoned_at = reg_row["tombstoned_at"]
        prior_idx = open_reg_index.get(key)
        selected.append(HistoryPlanEntry(
            source_id=None,
            source_superseded_by=None,
            table_name="registry",
            row_key={"id": reg_row["id"], "unit": reg_row["unit"]},
            op="update" if prior_idx is not None else "insert",
            image=_registry_image(reg_row),
            recorded_at=tombstoned_at,
            superseded_at=None,
            tombstone_closes=prior_idx,
        ))
    return selected


def build_import_plan(
    source: SourceSnapshot,
    target: TargetSnapshot,
    *,
    pk_columns: Mapping[str, tuple[str, ...]],
    history_tables: Mapping[str, tuple[str, ...]],
    import_now: datetime,
    unworked_stimuli: tuple[UnworkedStimulusCount, ...] = (),
) -> ImportPlan:
    """Validate snapshots and build the complete, atomic graph import plan."""
    translations = pair_social_copies(
        source.social_rows, target.social_rows, source.rows.get("edge", ()),
    )
    by_unit = _by_unit_map(translations)
    known_ids_by_unit: dict[str, set[str]] = defaultdict(set)
    for unit, gid in source.registry:
        known_ids_by_unit[unit].add(gid)
    for (unit, _), new_id in translations.items():
        known_ids_by_unit[unit].add(new_id)
    frozen_known = {u: frozenset(ids) for u, ids in known_ids_by_unit.items()}

    inserts, counts, translated_total = _plan_copy_and_merge(
        source, target, by_unit, pk_columns,
    )
    translated_total += _select_named_audit_rows(
        source, target, inserts, counts, by_unit, frozen_known,
    )
    registry_pairs, tombstones, new_tombstones = _plan_registry_and_tombstones(
        source, target, inserts, frozen_known, import_now,
    )
    history_entries = _plan_history(
        source, inserts, registry_pairs, new_tombstones, by_unit, history_tables,
    )

    for table in sorted(PRODUCTION_TABLES):
        counts[table] = TableImportCount(
            table, "production", source_only=source.source_only_counts.get(table, 0),
        )
    for table in sorted(REBUILD_TABLES):
        counts[table] = TableImportCount(
            table, "rebuild", skipped=source.skipped_counts.get(table, 0),
        )
    for table in sorted(NOT_COPIED_TABLES):
        counts[table] = TableImportCount(
            table, "not_copied", skipped=source.skipped_counts.get(table, 0),
        )
    counts["registry"] = TableImportCount(
        "registry", "import_managed",
        copied=len(registry_pairs), kept_target=len(target.registry),
    )
    counts["row_history"] = TableImportCount(
        "row_history", "import_managed", copied=len(history_entries),
    )

    report = GraphImportReport(
        table_counts=counts,
        rule_counts=aggregate_rule_counts(counts),
        translated_references=translated_total,
        social_translations=translations,
        tombstones=tuple(tombstones),
        history_rows_imported=len(history_entries),
        unworked_stimuli=unworked_stimuli,
    )
    return ImportPlan(
        registry_inserts=tuple(reg for reg, _ in registry_pairs),
        table_inserts={t: tuple(r for r, _ in pairs) for t, pairs in inserts.items()},
        history_entries=tuple(history_entries),
        report=report,
    )
