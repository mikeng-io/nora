"""Streaming cutover importer from a finished Cognitive Graph copy into a production copy.

Reads the finished copy in a REPEATABLE READ, READ ONLY transaction and writes into the target
inside one transaction with `SET LOCAL nora.row_history = 'off'`, refusing schema drift,
unsettled wakes, unworked stimuli, unknown tables, conflicts, and unresolved references.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_stimuli import EmissionPolicy
from nora.infra.sql import (
    cognitive_graph_schema,  # noqa: F401 — populates METADATA
    room_roster,  # noqa: F401 — populates METADATA
    schema_managed,  # noqa: F401 — populates METADATA
)
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    REGISTRY,
)
from nora.infra.sql.history import HISTORY_TABLES
from nora.infra.sql.migrations_runner import head_revision
from nora.infra.sql.schema import METADATA, ROW_HISTORY
from nora.memory.adapters.cutover_import_io import (
    PK_BATCH_SIZE,
    advance_sequences,
    analyze_temp_tables,
    check_existing_references,
    chunks,
    collect_row_stage,
    create_temp_tables,
    keyset_batches,
    pk_columns,
    pre_registered_edge_sql,
    read_row_count,
    resolve_missing_refs,
    stage_metadata,
    write_history,
    write_imported_tables,
    write_owned_registry,
)
from nora.memory.domain.cutover_plan import (
    build_import_report,
    canonical_scalar,
    check_derived_edge_match,
    check_derived_entity_match,
    classify_unworked_stimuli,
    pair_social_candidates,
    row_key_json,
    social_pairing_key,
)
from nora.memory.domain.cutover_rules import (
    AUDIT_IF_NAMED_TABLES,
    COPY_TABLES,
    MERGE_DERIVED_TABLES,
    NON_WAKE_STIMULUS_KINDS,
    NOT_COPIED_TABLES,
    PRODUCTION_TABLES,
    REBUILD_TABLES,
    REGISTERED_BEFORE_IMPORT_TABLES,
    SOCIAL_TRANSLATION_TABLES,
    GraphImportError,
    GraphImportRefusalCode,
    GraphImportReport,
    TableImportCount,
    UnworkedStimulusCount,
    item_about_edge_id,
    require_known_tables,
    translate_row_references,
    validate_unworked_stimuli,
)
from nora.memory.domain.wake import WakePolicy

_PASS_WRITE_TABLES: tuple[str, ...] = tuple(
    sorted(
        name for name in COPY_TABLES | MERGE_DERIVED_TABLES
        if "pass" in METADATA.tables[name].c and "unit" in METADATA.tables[name].c
    )
)
_SOCIAL_LOOKUP_COLS: Mapping[str, tuple[str, ...]] = {
    "social_item": ("unit", "network", "item_id"),
    "social_item_count": ("unit", "network", "item_id"),
    "social_item_state": ("unit", "network", "item_id"),
    "social_poll": ("unit", "network", "person", "stage", "recorded_at"),
}


def _canon(value: Any) -> Any:
    return str(value) if isinstance(value, UUID) else value


async def check_head(conn: AsyncConnection, expected: str, side: str) -> None:
    exists = await conn.scalar(sa.text("SELECT to_regclass('public.alembic_version') IS NOT NULL"))
    versions = (
        tuple(await conn.scalars(sa.text("SELECT version_num FROM public.alembic_version")))
        if exists
        else ()
    )
    if versions != (expected,):
        code: GraphImportRefusalCode = (
            "source_not_at_head" if side == "source" else "target_not_at_head"
        )
        raise GraphImportError(
            code,
            f"{side} database revision is {versions!r}, expected {expected!r}",
            details=tuple(str(v) for v in versions),
        )


async def _public_tables(conn: AsyncConnection) -> frozenset[str]:
    rows = await conn.scalars(
        sa.text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"),
    )
    return frozenset(rows.all())


async def _check_source_wakes(conn: AsyncConnection) -> None:
    c = GRAPH_STIMULUS_CLAIM.c
    in_flight = (await conn.execute(
        sa.select(c.unit, c.pass_id, c.claimant).where(c.state == "claimed")
        .order_by(c.unit, c.pass_id),
    )).all()
    if in_flight:
        raise GraphImportError(
            "wake_in_flight",
            f"source has {len(in_flight)} stimulus claim(s) still in flight",
            details=tuple(f"{r.unit}:{r.claimant}:{r.pass_id}" for r in in_flight),
        )
    resolved_partials: set[tuple[str, str]] = set()
    has_partial_table = await conn.scalar(
        sa.text("SELECT to_regclass('nora_eval_clock.backfill_partial') IS NOT NULL"),
    )
    if has_partial_table:
        unruled = (await conn.execute(sa.text(
            "SELECT unit, pass_id, cause FROM nora_eval_clock.backfill_partial "
            "WHERE resolution IS NULL ORDER BY unit, pass_id"
        ))).all()
        if unruled:
            raise GraphImportError(
                "unruled_partial_wake",
                f"source has {len(unruled)} partial wake(s) without a ruling",
                details=tuple(f"{r.unit}:{r.pass_id}:{r.cause}" for r in unruled),
            )
        ruled = (await conn.execute(sa.text(
            "SELECT unit, pass_id FROM nora_eval_clock.backfill_partial "
            "WHERE resolution IS NOT NULL"
        ))).all()
        resolved_partials = {(r.unit, r.pass_id) for r in ruled}
    parked = (await conn.execute(
        sa.select(c.unit, c.pass_id).distinct().where(c.state == "parked")
        .order_by(c.unit, c.pass_id),
    )).all()
    unruled_parked: list[str] = []
    for unit, pass_id in parked:
        if (unit, pass_id) in resolved_partials:
            continue
        if await _pass_wrote(conn, unit, pass_id):
            unruled_parked.append(f"{unit}:{pass_id}")
    if unruled_parked:
        raise GraphImportError(
            "unruled_partial_wake",
            f"source has {len(unruled_parked)} parked pass(es) that wrote without a ruling",
            details=tuple(unruled_parked),
        )


async def _pass_wrote(conn: AsyncConnection, unit: str, pass_id: str) -> bool:
    checks = [
        sa.exists().where(METADATA.tables[name].c.unit == unit,
                          METADATA.tables[name].c["pass"] == pass_id)
        for name in _PASS_WRITE_TABLES
    ]
    return bool(await conn.scalar(sa.select(sa.or_(*checks))))


async def _read_unworked_stimuli(
    conn: AsyncConnection,
    *,
    wake_policy: WakePolicy | None = None,
    emission: EmissionPolicy | None = None,
) -> tuple[UnworkedStimulusCount, ...]:
    s, c, r = GRAPH_STIMULUS.c, GRAPH_STIMULUS_CLAIM.c, REGISTRY.c
    claim_match = sa.and_(
        c.unit == s.unit, c.kind == s.kind, c.graph_id == s.graph_id,
        c.occurrence == s.occurrence, c.claimant == "wake",
    )
    reg_match = sa.and_(r.unit == s.unit, r.id == s.graph_id)
    month = sa.func.to_char(sa.func.timezone("UTC", s.eligible_at), "YYYY-MM").label("month")
    revoked = sa.or_(
        r.state == "tombstoned",
        sa.func.nora_graph_revoked(s.unit, s.graph_id),
    ).label("revoked")
    stmt = (
        sa.select(
            s.unit, month, revoked, s.source, s.platform, s.event_kind,
            sa.func.count().label("total"),
        )
        .select_from(
            GRAPH_STIMULUS
            .outerjoin(GRAPH_STIMULUS_CLAIM, claim_match)
            .outerjoin(REGISTRY, reg_match),
        )
        .where(
            s.kind.not_in(sorted(NON_WAKE_STIMULUS_KINDS)),
            sa.or_(c.state.is_(None), c.state != "closed"),
        )
        .group_by(s.unit, month, revoked, s.source, s.platform, s.event_kind)
    )
    rows = [
        (row.unit, row.month, bool(row.revoked), row.source, row.platform, row.event_kind,
         int(row.total))
        for row in (await conn.execute(stmt)).all()
    ]
    return classify_unworked_stimuli(rows, wake_policy=wake_policy, emission=emission)


async def _pair_social_copies(
    source_conn: AsyncConnection, target_conn: AsyncConnection,
) -> dict[tuple[str, str], str]:
    translations: dict[tuple[str, str], str] = {}
    for table_name in SOCIAL_TRANSLATION_TABLES:
        table = METADATA.tables[table_name]
        lookup_cols = _SOCIAL_LOOKUP_COLS[table_name]
        key_cols = [table.c[col] for col in lookup_cols]
        step = max(1, 5_000 // len(key_cols))
        source_keys: dict[tuple[str, str], bytes] = {}
        target_keys: dict[tuple[str, str], bytes] = {}
        async for batch in keyset_batches(
            source_conn, table,
            where=sa.and_(table.c.unit.is_not(None), table.c.graph_id.is_not(None)),
        ):
            uids = [(r["unit"], r["graph_id"]) for r in batch]
            present: set[tuple[str, str]] = set()
            for chunk in chunks(uids, 2_000):
                hits = (await target_conn.execute(
                    sa.select(table.c.unit, table.c.graph_id)
                    .where(sa.tuple_(table.c.unit, table.c.graph_id).in_(chunk)),
                )).all()
                present.update((h[0], h[1]) for h in hits)
            lookup_keys: set[tuple[Any, ...]] = set()
            for row in batch:
                uid = (row["unit"], row["graph_id"])
                if uid not in present:
                    source_keys[uid] = social_pairing_key(table_name, row)
                    lookup_keys.add(tuple(row[col] for col in lookup_cols))
            for chunk in chunks(sorted(lookup_keys), step):
                found = (await target_conn.execute(
                    sa.select(table).where(
                        table.c.unit.is_not(None),
                        table.c.graph_id.is_not(None),
                        sa.tuple_(*key_cols).in_(chunk),
                    ),
                )).mappings().all()
                for r in found:
                    target_keys[(r["unit"], r["graph_id"])] = social_pairing_key(
                        table_name, dict(r),
                    )
        translations.update(pair_social_candidates(table_name, source_keys, target_keys))

    if translations:
        e = EDGE.c
        for chunk in chunks(sorted(translations), 2_000):
            edges = (await source_conn.execute(
                sa.select(e.unit, e.id, e.src_id, e.dst_id).where(
                    e.type == "about", e.basis == "computed", e.writer == "SqlCognitiveGraph",
                    e.id.like("item-about:%"), sa.tuple_(e.unit, e.src_id).in_(chunk),
                ),
            )).all()
            for unit, edge_id, src_id, dst_id in edges:
                new_src = translations.get((unit, src_id))
                if new_src is not None:
                    new_edge_id = item_about_edge_id(new_src, dst_id)
                    if new_edge_id != edge_id:
                        translations[(unit, edge_id)] = new_edge_id
    return translations


async def _scan_copy_tables(
    source_conn: AsyncConnection,
    target_conn: AsyncConnection,
    by_unit: Mapping[str, Mapping[str, str]],
    counts: dict[str, TableImportCount],
) -> int:
    translated_total = 0
    for name in sorted(COPY_TABLES):
        table = METADATA.tables[name]
        pk_names = pk_columns(table)
        pk_cols = [table.c[col] for col in pk_names]
        copied = 0
        async for batch in keyset_batches(source_conn, table):
            translated_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
            pk_vals: list[tuple[Any, ...]] = []
            for orig in batch:
                row, delta = translate_row_references(
                    name, orig, by_unit.get(orig.get("unit", ""), {}),
                )
                translated_total += delta
                translated_rows.append((orig, row))
                pk_vals.append(tuple(row[col] for col in pk_names))
            step = max(1, 5_000 // len(pk_cols))
            for chunk in chunks(pk_vals, step):
                pred = (
                    pk_cols[0].in_([k[0] for k in chunk])
                    if len(pk_cols) == 1
                    else sa.tuple_(*pk_cols).in_(chunk)
                )
                conflict = (await target_conn.execute(
                    sa.select(*pk_cols).where(pred).limit(1),
                )).first()
                if conflict is not None:
                    val = tuple(canonical_scalar(v) for v in conflict)
                    raise GraphImportError(
                        "target_conflict",
                        f"target already holds {name} row {val!r}",
                        details=(f"{name}:{val!r}",),
                    )
            owned: list[tuple[str, str, str, str]] = []
            refs: list[tuple[str, str, str]] = []
            hist_keys: list[tuple[str, str, str, str]] = []
            for orig, row in translated_rows:
                collect_row_stage(name, orig, row, owned, refs, hist_keys)
            await stage_metadata(target_conn, owned, refs, hist_keys)
            copied += len(translated_rows)
        counts[name] = TableImportCount(name, "copy", copied=copied)
    return translated_total


async def _scan_derived_tables(
    source_conn: AsyncConnection,
    target_conn: AsyncConnection,
    by_unit: Mapping[str, Mapping[str, str]],
    counts: dict[str, TableImportCount],
) -> int:
    translated_total = 0
    e_copied = e_kept = 0
    ec = ENTITY.c
    async for batch in keyset_batches(source_conn, ENTITY):
        translated_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
        keys: list[tuple[str, str]] = []
        for orig in batch:
            row, delta = translate_row_references("entity", orig, by_unit.get(orig["unit"], {}))
            translated_total += delta
            translated_rows.append((orig, row))
            keys.append((row["unit"], row["id"]))
        tgt_map: dict[tuple[str, str], dict[str, Any]] = {}
        for chunk in chunks(keys, 2_000):
            found = (await target_conn.execute(
                sa.select(
                    ec.unit, ec.id, ec.pointer_kind, ec.pointer_ref,
                    ec.source_ref_kind, ec.source_ref_value, ec.state,
                ).where(sa.tuple_(ec.unit, ec.id).in_(chunk)),
            )).mappings().all()
            for r in found:
                tgt_map[(r["unit"], r["id"])] = dict(r)
        owned: list[tuple[str, str, str, str]] = []
        refs: list[tuple[str, str, str]] = []
        hist_keys: list[tuple[str, str, str, str]] = []
        for orig, row in translated_rows:
            key = (row["unit"], row["id"])
            if key in tgt_map:
                check_derived_entity_match(row, tgt_map[key])
                e_kept += 1
            else:
                collect_row_stage("entity", orig, row, owned, refs, hist_keys)
                e_copied += 1
        await stage_metadata(target_conn, owned, refs, hist_keys)
    counts["entity"] = TableImportCount(
        "entity", "merge_derived", copied=e_copied, kept_target=e_kept,
    )

    skipped_edges = await read_row_count(source_conn, "edge", where=pre_registered_edge_sql())
    ed_copied = ed_kept = 0
    edc = EDGE.c
    async for batch in keyset_batches(source_conn, EDGE, where=~pre_registered_edge_sql()):
        translated_rows = []
        keys = []
        for orig in batch:
            unit_map = by_unit.get(orig["unit"], {})
            row, delta = translate_row_references("edge", orig, unit_map)
            translated_total += delta
            if row["id"] in unit_map:
                row["id"] = unit_map[row["id"]]
                translated_total += 1
            translated_rows.append((orig, row))
            keys.append((row["unit"], row["id"]))
        tgt_map = {}
        for chunk in chunks(keys, 2_000):
            found = (await target_conn.execute(
                sa.select(edc.unit, edc.id, edc.type, edc.basis, edc.src_id, edc.dst_id, edc.state)
                .where(sa.tuple_(edc.unit, edc.id).in_(chunk)),
            )).mappings().all()
            for r in found:
                tgt_map[(r["unit"], r["id"])] = dict(r)
        owned, refs, hist_keys = [], [], []
        for orig, row in translated_rows:
            key = (row["unit"], row["id"])
            if key in tgt_map:
                check_derived_edge_match(row, tgt_map[key])
                ed_kept += 1
            else:
                collect_row_stage("edge", orig, row, owned, refs, hist_keys)
                ed_copied += 1
        await stage_metadata(target_conn, owned, refs, hist_keys)
    counts["edge"] = TableImportCount(
        "edge", "merge_derived", copied=ed_copied, kept_target=ed_kept, skipped=skipped_edges,
    )
    return translated_total


async def _select_named_audit_rows(
    source_conn: AsyncConnection,
    target_conn: AsyncConnection,
    counts: dict[str, TableImportCount],
    by_unit: Mapping[str, Mapping[str, str]],
) -> tuple[dict[str, list[Any]], int]:
    selected_pks: dict[str, list[Any]] = {t: [] for t in AUDIT_IF_NAMED_TABLES}
    seen_pks: dict[str, set[Any]] = {t: set() for t in AUDIT_IF_NAMED_TABLES}
    translated_total = 0

    while True:
        candidates = (await target_conn.execute(sa.text(
            "SELECT DISTINCT r.unit, r.ref_id FROM _cutover_refs r "
            "LEFT JOIN registry t ON t.unit = r.unit AND t.id = r.ref_id "
            "LEFT JOIN _cutover_owned_reg o ON o.unit = r.unit AND o.new_id = r.ref_id "
            "WHERE t.id IS NULL AND o.new_id IS NULL ORDER BY r.unit, r.ref_id"
        ))).all()
        if not candidates:
            break
        added_any = False
        cand_pairs = [(r[0], r[1]) for r in candidates]
        for table_name in sorted(AUDIT_IF_NAMED_TABLES):
            table = METADATA.tables[table_name]
            matched: list[dict[str, Any]] = []
            for chunk in chunks(cand_pairs, 2_000):
                rows = (await source_conn.execute(
                    sa.select(table).where(sa.tuple_(table.c.unit, table.c.graph_id).in_(chunk)),
                )).mappings().all()
                matched.extend(dict(r) for r in rows)
            if not matched:
                continue
            tgt_existing: dict[Any, tuple[str | None, str | None]] = {}
            for chunk in chunks([r["id"] for r in matched], 2_000):
                found = (await target_conn.execute(
                    sa.select(table.c.id, table.c.unit, table.c.graph_id)
                    .where(table.c.id.in_(chunk)),
                )).all()
                for row_id, unit, gid in found:
                    tgt_existing[_canon(row_id)] = (unit, gid)
            await _refuse_deleted_audit(target_conn, table, [
                row for row in matched if _canon(row["id"]) not in tgt_existing
            ])
            owned: list[tuple[str, str, str, str]] = []
            refs: list[tuple[str, str, str]] = []
            hist_keys: list[tuple[str, str, str, str]] = []
            for orig in matched:
                pk_canon = _canon(orig["id"])
                if pk_canon in seen_pks[table_name]:
                    continue
                uid = (orig["unit"], orig["graph_id"])
                if pk_canon in tgt_existing:
                    if tgt_existing[pk_canon] == uid:
                        seen_pks[table_name].add(pk_canon)
                        continue
                    raise GraphImportError(
                        "target_conflict",
                        f"target owns {table_name} row {pk_canon!r} with a different graph id",
                        details=(f"{table_name}:{pk_canon}",),
                    )
                row, delta = translate_row_references(
                    table_name, orig, by_unit.get(orig["unit"], {}),
                )
                translated_total += delta
                collect_row_stage(table_name, orig, row, owned, refs, hist_keys)
                selected_pks[table_name].append(orig["id"])
                seen_pks[table_name].add(pk_canon)
                added_any = True
            await stage_metadata(target_conn, owned, refs, hist_keys)
        if not added_any:
            break

    for table_name in sorted(AUDIT_IF_NAMED_TABLES):
        total = await read_row_count(source_conn, table_name)
        copied = len(selected_pks[table_name])
        counts[table_name] = TableImportCount(
            table_name, "audit_if_named", copied=copied, skipped=total - copied,
        )
    return selected_pks, translated_total


async def _refuse_deleted_audit(
    target_conn: AsyncConnection, table: sa.Table, rows: list[dict[str, Any]],
) -> None:
    """Refuse to copy back an audit row whose deletion production's history holds."""
    keys = HISTORY_TABLES.get(table.name)
    if keys is None or not rows:
        return
    h = ROW_HISTORY.c
    deleted: list[str] = []
    for chunk in chunks([row_key_json(row, keys) for row in rows], 2_000):
        deleted.extend(await target_conn.scalars(sa.select(sa.cast(h.row_key, sa.Text)).where(
            h.table_name == table.name, h.op == "delete",
            h.row_key.in_([sa.cast(sa.literal(key), pg.JSONB) for key in chunk]),
        ).distinct()))
    if deleted:
        raise GraphImportError(
            "audit_deleted",
            f"production's history holds the deletion of {len(deleted)} {table.name} row(s) "
            "the import would copy",
            details=tuple(sorted(f"{table.name}:{key}" for key in deleted)),
        )


async def _count_production_and_skipped(
    source_conn: AsyncConnection,
    target_conn: AsyncConnection,
    counts: dict[str, TableImportCount],
) -> None:
    for name in sorted(PRODUCTION_TABLES):
        table = METADATA.tables[name]
        if await source_conn.scalar(sa.select(sa.literal(1)).select_from(table).limit(1)) is None:
            counts[name] = TableImportCount(name, "production", source_only=0)
            continue
        pk_names = pk_columns(table)
        pk_cols = [table.c[col] for col in pk_names]
        source_only = 0
        async for batch in keyset_batches(
            source_conn, table, columns=pk_cols, batch_size=PK_BATCH_SIZE,
        ):
            if table.name == "presence_places":
                held: set[tuple[Any, ...]] = set()
                for chunk in chunks(sorted({row["circle_id"] for row in batch}), 5_000):
                    held.update(tuple(r) for r in (await target_conn.execute(
                        sa.select(*pk_cols).where(table.c.circle_id.in_(chunk)),
                    )).all())
                source_only += sum(
                    tuple(row[col] for col in pk_names) not in held for row in batch
                )
                continue
            keys = [tuple(row[col] for col in pk_names) for row in batch]
            step = max(1, 5_000 // len(pk_cols))
            matched_total = 0
            for chunk in chunks(keys, step):
                pred = (
                    pk_cols[0].in_([k[0] for k in chunk])
                    if len(pk_cols) == 1
                    else sa.tuple_(*pk_cols).in_(chunk)
                )
                matched_total += int(await target_conn.scalar(
                    sa.select(sa.func.count()).select_from(table).where(pred),
                ) or 0)
            source_only += len(keys) - matched_total
        counts[name] = TableImportCount(name, "production", source_only=source_only)

    for name in sorted(REGISTERED_BEFORE_IMPORT_TABLES):
        counts[name] = TableImportCount(
            name, "registered_before_import",
            kept_target=await read_row_count(target_conn, name),
            skipped=await read_row_count(source_conn, name),
        )
    for name in sorted(REBUILD_TABLES):
        counts[name] = TableImportCount(
            name, "rebuild", skipped=await read_row_count(source_conn, name),
        )
    for name in sorted(NOT_COPIED_TABLES):
        counts[name] = TableImportCount(
            name, "not_copied", skipped=await read_row_count(source_conn, name),
        )


async def import_graph(
    source_engine: AsyncEngine,
    target_engine: AsyncEngine,
    *,
    now: datetime | None = None,
    accepted_unworked: Mapping[str, int] | None = None,
    wake_policy: WakePolicy | None = None,
    emission: EmissionPolicy | None = None,
) -> GraphImportReport:
    """Import the Cognitive Graph from `source_engine` (read-only) into `target_engine`."""
    expected_head = head_revision()
    import_now = now or datetime.now(UTC)

    async with source_engine.connect() as raw_source:
        source_conn = await raw_source.execution_options(isolation_level="REPEATABLE READ")
        await source_conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        async with target_engine.begin() as target_conn:
            await check_head(source_conn, expected_head, "source")
            await check_head(target_conn, expected_head, "target")
            require_known_tables((await _public_tables(source_conn))
                                 | (await _public_tables(target_conn)))
            await _check_source_wakes(source_conn)
            unworked_stimuli = validate_unworked_stimuli(
                await _read_unworked_stimuli(
                    source_conn, wake_policy=wake_policy, emission=emission,
                ),
                accepted_unworked,
            )

            translations = await _pair_social_copies(source_conn, target_conn)
            by_unit: dict[str, dict[str, str]] = defaultdict(dict)
            for (unit, old_id), new_id in translations.items():
                by_unit[unit][old_id] = new_id

            target_reg_before = await read_row_count(target_conn, "registry")
            await create_temp_tables(target_conn)
            counts: dict[str, TableImportCount] = {}
            translated_total = await _scan_copy_tables(source_conn, target_conn, by_unit, counts)
            translated_total += await _scan_derived_tables(
                source_conn, target_conn, by_unit, counts,
            )
            await analyze_temp_tables(target_conn, "_cutover_refs", "_cutover_owned_reg")
            selected_audit_pks, audit_delta = await _select_named_audit_rows(
                source_conn, target_conn, counts, by_unit,
            )
            translated_total += audit_delta
            await check_existing_references(source_conn, target_conn)

            await target_conn.exec_driver_sql("SET LOCAL nora.row_history = 'off'")
            reg_inserted, tombstones = await write_owned_registry(source_conn, target_conn)
            tomb_inserted, new_tombstones = await resolve_missing_refs(
                source_conn, target_conn, import_now, tombstones,
            )
            await write_imported_tables(
                source_conn, target_conn, counts, selected_audit_pks, by_unit,
            )
            history_written = await write_history(
                source_conn, target_conn, new_tombstones, by_unit,
            )
            await _count_production_and_skipped(source_conn, target_conn, counts)
            await advance_sequences(target_conn)

            counts["registry"] = TableImportCount(
                "registry", "import_managed",
                copied=reg_inserted + tomb_inserted, kept_target=target_reg_before,
            )
            counts["row_history"] = TableImportCount(
                "row_history", "import_managed", copied=history_written,
            )
            return build_import_report(
                counts,
                translated_references=translated_total,
                social_translations=translations,
                tombstones=tombstones,
                history_rows_imported=history_written,
                unworked_stimuli=unworked_stimuli,
            )
