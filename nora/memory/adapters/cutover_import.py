"""Import the backfill Cognitive Graph from a finished copy into a registered production copy.

Reads the finished copy inside a READ ONLY transaction and writes into the target inside one
transaction with `SET LOCAL nora.row_history = 'off'`, refusing unsettled wakes, schema drift,
unknown tables, conflicting derived rows, ambiguous social copies, and unresolved references.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql import (
    cognitive_graph_schema,  # noqa: F401 — populates METADATA
    room_roster,  # noqa: F401 — populates METADATA
    schema_managed,  # noqa: F401 — populates METADATA
)
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    REGISTRY,
)
from nora.infra.sql.cognitive_graph_store import content_digest
from nora.infra.sql.history import HISTORY_TABLES
from nora.infra.sql.migrations_runner import head_revision
from nora.infra.sql.schema import METADATA, ROW_HISTORY
from nora.memory.domain.cutover_plan import (
    HistoryPlanEntry,
    ImportPlan,
    SourceSnapshot,
    TargetSnapshot,
    build_import_plan,
)
from nora.memory.domain.cutover_rules import (
    AUDIT_IF_NAMED_TABLES,
    COPY_TABLES,
    IMPORT_INSERT_ORDER,
    MERGE_DERIVED_TABLES,
    NON_WAKE_STIMULUS_KINDS,
    NOT_COPIED_TABLES,
    PRODUCTION_TABLES,
    REBUILD_TABLES,
    SOCIAL_TRANSLATION_TABLES,
    TABLE_RULES,
    GraphImportError,
    GraphImportRefusalCode,
    GraphImportReport,
    UnworkedStimulusCount,
    require_known_tables,
    validate_unworked_stimuli,
)

_SEQUENCE_TABLES: tuple[str, ...] = (
    "dispute",
    "forget_request",
    "watch_result",
    "expired_coverage",
    "presence_event",
    "nora_act_outcome",
)
_PASS_WRITE_TABLES: tuple[str, ...] = tuple(
    sorted(
        name for name in COPY_TABLES | MERGE_DERIVED_TABLES
        if "pass" in METADATA.tables[name].c and "unit" in METADATA.tables[name].c
    )
)


def _pk_columns(table: sa.Table) -> tuple[str, ...]:
    if table.name == "presence_places":
        return ("circle_id", "place_id", "unit")
    return tuple(col.name for col in table.primary_key)


def _canon(value: Any) -> Any:
    return str(value) if isinstance(value, UUID) else value


async def _check_head(conn: AsyncConnection, expected: str, side: str) -> None:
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
        wrote = await _pass_wrote(conn, unit, pass_id)
        if wrote:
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


async def _read_unworked_stimuli(conn: AsyncConnection) -> tuple[UnworkedStimulusCount, ...]:
    s, c = GRAPH_STIMULUS.c, GRAPH_STIMULUS_CLAIM.c
    match = sa.and_(
        c.unit == s.unit,
        c.kind == s.kind,
        c.graph_id == s.graph_id,
        c.occurrence == s.occurrence,
        c.claimant == "wake",
    )
    month = sa.func.to_char(sa.func.timezone("UTC", s.eligible_at), "YYYY-MM").label("month")
    stmt = (
        sa.select(s.unit, month, sa.func.count().label("total"))
        .select_from(GRAPH_STIMULUS.outerjoin(GRAPH_STIMULUS_CLAIM, match))
        .where(
            s.kind.not_in(sorted(NON_WAKE_STIMULUS_KINDS)),
            sa.or_(c.state.is_(None), c.state != "closed"),
        )
        .group_by(s.unit, month)
        .order_by(s.unit, month)
    )
    rows = (await conn.execute(stmt)).all()
    return tuple(UnworkedStimulusCount(r.unit, r.month, int(r.total)) for r in rows)


async def _read_all_rows(conn: AsyncConnection, name: str) -> list[dict[str, Any]]:
    table = METADATA.tables[name]
    rows = (await conn.execute(sa.select(table))).mappings().all()
    return [dict(r) for r in rows]


async def _read_pk_set(conn: AsyncConnection, name: str) -> frozenset[tuple[Any, ...]]:
    table = METADATA.tables[name]
    cols = [table.c[col] for col in _pk_columns(table)]
    rows = (await conn.execute(sa.select(*cols))).all()
    return frozenset(tuple(_canon(v) for v in row) for row in rows)


async def _read_row_count(conn: AsyncConnection, name: str) -> int:
    table = METADATA.tables[name]
    return int(await conn.scalar(sa.select(sa.func.count()).select_from(table)) or 0)


async def _read_missing_evidence(
    conn: AsyncConnection,
    source_registry: Mapping[tuple[str, str], Mapping[str, Any]],
    target_registry: Mapping[tuple[str, str], Mapping[str, Any]],
) -> dict[tuple[str, str], tuple[str, datetime | None]]:
    by_table: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for (unit, gid), reg in source_registry.items():
        if (unit, gid) in target_registry or reg["state"] != "live":
            continue
        tname = reg["table_name"] or ""
        if TABLE_RULES.get(tname) in {"production", "rebuild"} and tname in METADATA.tables:
            by_table[tname].append((unit, gid))

    details: dict[tuple[str, str], tuple[str, datetime | None]] = {}
    for tname, keys in sorted(by_table.items()):
        table = METADATA.tables[tname]
        if "graph_id" not in table.c or "unit" not in table.c:
            continue
        rows = (await conn.execute(
            sa.select(table).where(sa.tuple_(table.c.unit, table.c.graph_id).in_(keys)),
        )).mappings().all()
        for row in rows:
            uid = (row["unit"], row["graph_id"])
            if tname == "graph_exchange":
                digest = row["graph_id"]
            else:
                try:
                    digest = content_digest(tname, row)
                except StopIteration:
                    digest = hashlib.sha256(row["graph_id"].encode("utf-8")).hexdigest()
            details[uid] = (digest, row.get("occurred_at"))
    return details


async def _load_snapshots(
    source_conn: AsyncConnection, target_conn: AsyncConnection,
) -> tuple[SourceSnapshot, TargetSnapshot, dict[str, tuple[str, ...]]]:
    src_reg_rows = await _read_all_rows(source_conn, "registry")
    tgt_reg_rows = await _read_all_rows(target_conn, "registry")
    source_registry = {(r["unit"], r["id"]): r for r in src_reg_rows}
    target_registry = {(r["unit"], r["id"]): r for r in tgt_reg_rows}

    source_rows = {
        name: await _read_all_rows(source_conn, name)
        for name in IMPORT_INSERT_ORDER
    }
    source_social = {
        name: await _read_all_rows(source_conn, name)
        for name in SOCIAL_TRANSLATION_TABLES
    }
    target_social = {
        name: await _read_all_rows(target_conn, name)
        for name in SOCIAL_TRANSLATION_TABLES
    }
    target_entities = {
        (r["unit"], r["id"]): r for r in await _read_all_rows(target_conn, "entity")
    }
    target_edges = {
        (r["unit"], r["id"]): r for r in await _read_all_rows(target_conn, "edge")
    }
    pk_columns = {name: _pk_columns(METADATA.tables[name]) for name in COPY_TABLES}
    existing_pks = {name: await _read_pk_set(target_conn, name) for name in COPY_TABLES}
    audit_existing = {
        name: {
            _canon(r["id"]): (r["unit"], r["graph_id"])
            for r in await _read_all_rows(target_conn, name)
        }
        for name in AUDIT_IF_NAMED_TABLES
    }

    source_only_counts: dict[str, int] = {}
    for name in sorted(PRODUCTION_TABLES):
        src_count = await _read_row_count(source_conn, name)
        if src_count == 0:
            source_only_counts[name] = 0
            continue
        src_pks = await _read_pk_set(source_conn, name)
        tgt_pks = await _read_pk_set(target_conn, name)
        source_only_counts[name] = len(src_pks - tgt_pks)

    skipped_counts = {
        name: await _read_row_count(source_conn, name)
        for name in sorted(REBUILD_TABLES | NOT_COPIED_TABLES)
    }

    relevant_history_tables = sorted(
        (COPY_TABLES | MERGE_DERIVED_TABLES | AUDIT_IF_NAMED_TABLES | {"registry"})
        & set(HISTORY_TABLES)
    )
    history = [
        dict(r) for r in (await source_conn.execute(
            sa.select(ROW_HISTORY)
            .where(ROW_HISTORY.c.table_name.in_(relevant_history_tables))
            .order_by(ROW_HISTORY.c.id.asc()),
        )).mappings().all()
    ]
    missing_evidence = await _read_missing_evidence(source_conn, source_registry, target_registry)

    return (
        SourceSnapshot(
            registry=source_registry,
            rows=source_rows,
            social_rows=source_social,
            history=history,
            source_only_counts=source_only_counts,
            skipped_counts=skipped_counts,
            missing_evidence=missing_evidence,
        ),
        TargetSnapshot(
            registry=target_registry,
            entities=target_entities,
            edges=target_edges,
            social_rows=target_social,
            existing_pks=existing_pks,
            audit_existing=audit_existing,
        ),
        pk_columns,
    )


def _insertable_rows(table: sa.Table, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    columns = tuple(col.name for col in table.columns if col.computed is None)
    return [{col: row[col] for col in columns if col in row} for row in rows]


async def _write_history(
    conn: AsyncConnection, entries: Sequence[HistoryPlanEntry],
) -> None:
    if not entries:
        return
    ids = list(await conn.scalars(
        sa.select(sa.func.nextval(sa.func.pg_get_serial_sequence("row_history", "id")))
        .select_from(sa.func.generate_series(1, len(entries))),
    ))
    source_to_new: dict[int, int] = {
        entry.source_id: new_id
        for entry, new_id in zip(entries, ids, strict=True)
        if entry.source_id is not None
    }
    closed_by: dict[int, tuple[int, datetime]] = {
        entry.tombstone_closes: (new_id, entry.recorded_at)
        for entry, new_id in zip(entries, ids, strict=True)
        if entry.tombstone_closes is not None
    }
    payload: list[dict[str, Any]] = []
    for idx, (entry, new_id) in enumerate(zip(entries, ids, strict=True)):
        superseded_by = (
            source_to_new[entry.source_superseded_by]
            if entry.source_superseded_by is not None
            else None
        )
        superseded_at = entry.superseded_at
        if idx in closed_by:
            superseded_by, superseded_at = closed_by[idx]
        payload.append({
            "id": new_id,
            "table_name": entry.table_name,
            "row_key": entry.row_key,
            "op": entry.op,
            "image": entry.image,
            "recorded_at": entry.recorded_at,
            "superseded_at": superseded_at,
            "superseded_by": superseded_by,
        })
    await conn.execute(sa.insert(ROW_HISTORY), payload)


async def _advance_sequences(conn: AsyncConnection) -> None:
    for name in _SEQUENCE_TABLES:
        table = METADATA.tables[name]
        highest = await conn.scalar(sa.select(sa.func.max(table.c.id)))
        if highest is None:
            continue
        seq = await conn.scalar(sa.select(sa.func.pg_get_serial_sequence(name, "id")))
        if seq is not None:
            await conn.execute(
                sa.text(
                    "SELECT setval(:seq, GREATEST(:highest, coalesce((SELECT last_value FROM "
                    "pg_sequences WHERE schemaname = 'public' AND sequencename = :bare), 0)), "
                    "true)"
                ),
                {"seq": seq, "highest": int(highest), "bare": seq.split(".")[-1]},
            )


async def _write_plan(conn: AsyncConnection, plan: ImportPlan) -> None:
    await conn.exec_driver_sql("SET LOCAL nora.row_history = 'off'")
    if plan.registry_inserts:
        await conn.execute(sa.insert(REGISTRY), _insertable_rows(REGISTRY, plan.registry_inserts))
    for name in IMPORT_INSERT_ORDER:
        rows = plan.table_inserts.get(name, ())
        if not rows:
            continue
        table = METADATA.tables[name]
        await conn.execute(sa.insert(table), _insertable_rows(table, rows))
    await _write_history(conn, plan.history_entries)
    await _advance_sequences(conn)


async def import_graph(
    source_engine: AsyncEngine,
    target_engine: AsyncEngine,
    *,
    now: datetime | None = None,
    accepted_unworked: Mapping[str, int] | None = None,
) -> GraphImportReport:
    """Import the Cognitive Graph from `source_engine` (read-only) into `target_engine`."""
    expected_head = head_revision()
    import_now = now or datetime.now(UTC)

    async with source_engine.connect() as raw_source:
        source_conn = await raw_source.execution_options(isolation_level="REPEATABLE READ")
        await source_conn.exec_driver_sql("SET TRANSACTION READ ONLY")
        async with target_engine.begin() as target_conn:
            await _check_head(source_conn, expected_head, "source")
            await _check_head(target_conn, expected_head, "target")
            require_known_tables((await _public_tables(source_conn))
                                 | (await _public_tables(target_conn)))
            await _check_source_wakes(source_conn)
            unworked_stimuli = validate_unworked_stimuli(
                await _read_unworked_stimuli(source_conn),
                accepted_unworked,
            )

            source_snap, target_snap, pk_columns = await _load_snapshots(source_conn, target_conn)
            plan = build_import_plan(
                source_snap,
                target_snap,
                pk_columns=pk_columns,
                history_tables=HISTORY_TABLES,
                import_now=import_now,
                unworked_stimuli=unworked_stimuli,
            )
            await _write_plan(target_conn, plan)
            return plan.report
