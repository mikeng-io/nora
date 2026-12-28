"""Bounded-batch SQL staging, registry/table writing, and history renumbering for cutover import.

Uses Postgres temp tables (`ON COMMIT DROP`) and keyset pagination, so memory doesn't grow with
the whole registry or history. These are held without a bound: a digest for each social row that
production has no identical copy of, and for its candidates there; the message rows the graph names;
every version of the rows in one batch; and the ids of paired copies and tombstones.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import EDGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import content_digest
from nora.infra.sql.history import HISTORY_TABLES
from nora.infra.sql.schema import METADATA, ROW_HISTORY
from nora.memory.domain.cutover_plan import (
    make_missing_evidence_tombstone,
    registry_image,
    row_key_json,
    translate_history_image,
)
from nora.memory.domain.cutover_rules import (
    AUDIT_IF_NAMED_TABLES,
    GRAPH_ID_OWNERS,
    IMPORT_INSERT_ORDER,
    MERGE_DERIVED_TABLES,
    TABLE_RULES,
    GraphImportError,
    TableImportCount,
    TombstoneRecord,
    extract_references,
    translate_row_references,
)

BATCH_SIZE = 5_000
HISTORY_BATCH_SIZE = 2_000
PK_BATCH_SIZE = 10_000
_MAX_BIND_PARAMS = 20_000

_SEQUENCE_TABLES: tuple[str, ...] = (
    "dispute",
    "forget_request",
    "watch_result",
    "expired_coverage",
    "presence_event",
    "nora_act_outcome",
)


def pk_columns(table: sa.Table) -> tuple[str, ...]:
    """Return the ordering/identity columns for `table` (special-casing `presence_places`)."""
    if table.name == "presence_places":
        return ("circle_id", "place_id", "unit")
    return tuple(col.name for col in table.primary_key)


def chunks(items: Sequence[Any], size: int) -> list[Sequence[Any]]:
    """Slice `items` into bounded sequential chunks of at most `size` elements."""
    return [items[i:i + size] for i in range(0, len(items), size)]


def pre_registered_edge_sql() -> sa.ColumnElement[bool]:
    """SQL predicate matching exchange/media edges that registration builds before import."""
    e = EDGE.c
    return sa.or_(
        e.writer == "SqlExchanges",
        sa.and_(e.type == "carries", e.writer == "SqlRecordStore", e.id.like("item-edge:%")),
    )


def _insertable_rows(table: sa.Table, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    columns = tuple(col.name for col in table.columns if col.computed is None)
    return [{col: row[col] for col in columns if col in row} for row in rows]


async def insert_table_batches(
    conn: AsyncConnection, table: sa.Table, rows: Sequence[Mapping[str, Any]],
) -> None:
    """Insert `rows` into `table` in parameter-safe bounded batches."""
    if not rows:
        return
    payload = _insertable_rows(table, rows)
    col_count = max(1, len(payload[0]))
    step = max(1, min(BATCH_SIZE, _MAX_BIND_PARAMS // col_count))
    for chunk in chunks(payload, step):
        await conn.execute(sa.insert(table), chunk)


async def read_row_count(
    conn: AsyncConnection, name: str, *, where: sa.ColumnElement[bool] | None = None,
) -> int:
    """Count rows in `name` (optionally filtered) without loading row data into Python."""
    table = METADATA.tables[name]
    stmt = sa.select(sa.func.count()).select_from(table)
    if where is not None:
        stmt = stmt.where(where)
    return int(await conn.scalar(stmt) or 0)


async def keyset_batches(
    conn: AsyncConnection,
    table: sa.Table,
    *,
    where: sa.ColumnElement[bool] | None = None,
    columns: Sequence[sa.ColumnElement[Any]] | None = None,
    batch_size: int = BATCH_SIZE,
) -> AsyncIterator[list[dict[str, Any]]]:
    """Yield bounded batches of `table` in PK order using index-friendly keyset pagination."""
    pk_names = pk_columns(table)
    pk_cols = [table.c[col] for col in pk_names]
    selected = list(columns) if columns is not None else [table]
    if table.name == "presence_places":
        offset = 0
        while True:
            stmt = (
                sa.select(*selected)
                .order_by(table.c.circle_id, table.c.place_id, table.c.unit.nulls_first())
                .offset(offset)
                .limit(batch_size)
            )
            if where is not None:
                stmt = stmt.where(where)
            batch = [dict(r) for r in (await conn.execute(stmt)).mappings().all()]
            if not batch:
                return
            yield batch
            if len(batch) < batch_size:
                return
            offset += len(batch)
    last_pk: tuple[Any, ...] | None = None
    while True:
        stmt = sa.select(*selected).order_by(*pk_cols).limit(batch_size)
        if where is not None:
            stmt = stmt.where(where)
        if last_pk is not None:
            if len(pk_cols) == 1:
                stmt = stmt.where(pk_cols[0] > sa.literal(last_pk[0], pk_cols[0].type))
            else:
                stmt = stmt.where(sa.tuple_(*pk_cols) > sa.tuple_(*last_pk))
        batch = [dict(r) for r in (await conn.execute(stmt)).mappings().all()]
        if not batch:
            return
        yield batch
        if len(batch) < batch_size:
            return
        last_pk = tuple(batch[-1][name] for name in pk_names)


async def create_temp_tables(conn: AsyncConnection) -> None:
    """Create transaction-scoped staging tables on the target connection."""
    for ddl in (
        """
        CREATE TEMP TABLE _cutover_owned_reg (
            unit TEXT NOT NULL,
            orig_id TEXT NOT NULL,
            new_id TEXT NOT NULL,
            owner_table TEXT NOT NULL,
            PRIMARY KEY (unit, new_id)
        ) ON COMMIT DROP
        """,
        "CREATE INDEX _cutover_owned_reg_tbl ON _cutover_owned_reg (owner_table, unit, orig_id)",
        """
        CREATE TEMP TABLE _cutover_refs (
            unit TEXT NOT NULL,
            ref_id TEXT NOT NULL,
            src_table TEXT NOT NULL,
            PRIMARY KEY (unit, ref_id, src_table)
        ) ON COMMIT DROP
        """,
        """
        CREATE TEMP TABLE _cutover_hist_keys (
            table_name TEXT NOT NULL,
            orig_key JSONB NOT NULL,
            new_key JSONB NOT NULL,
            unit TEXT NOT NULL,
            PRIMARY KEY (table_name, orig_key)
        ) ON COMMIT DROP
        """,
        """
        CREATE TEMP TABLE _cutover_hist_ids (
            source_id BIGINT PRIMARY KEY,
            source_superseded_by BIGINT,
            new_id BIGINT,
            table_name TEXT NOT NULL,
            orig_key JSONB NOT NULL
        ) ON COMMIT DROP
        """,
    ):
        await conn.exec_driver_sql(ddl)


async def analyze_temp_tables(conn: AsyncConnection, *names: str) -> None:
    """Collect planner statistics for filled staging tables, which autovacuum never sees."""
    for name in names:
        await conn.exec_driver_sql(f'ANALYZE "{name}"')


async def stage_metadata(
    conn: AsyncConnection,
    owned: Sequence[tuple[str, str, str, str]],
    refs: Sequence[tuple[str, str, str]],
    hist_keys: Sequence[tuple[str, str, str, str]],
) -> None:
    """Insert owned registry keys, reference keys, and history keys into target temp tables."""
    if owned:
        stmt = sa.text(
            "INSERT INTO _cutover_owned_reg (unit, orig_id, new_id, owner_table) "
            "SELECT * FROM unnest(:u, :oi, :ni, :ot) ON CONFLICT DO NOTHING"
        ).bindparams(
            sa.bindparam("u", type_=pg.ARRAY(sa.Text)),
            sa.bindparam("oi", type_=pg.ARRAY(sa.Text)),
            sa.bindparam("ni", type_=pg.ARRAY(sa.Text)),
            sa.bindparam("ot", type_=pg.ARRAY(sa.Text)),
        )
        for chunk in chunks(owned, BATCH_SIZE):
            await conn.execute(stmt, {
                "u": [r[0] for r in chunk], "oi": [r[1] for r in chunk],
                "ni": [r[2] for r in chunk], "ot": [r[3] for r in chunk],
            })
    if refs:
        stmt = sa.text(
            "INSERT INTO _cutover_refs (unit, ref_id, src_table) "
            "SELECT * FROM unnest(:u, :ri, :st) ON CONFLICT DO NOTHING"
        ).bindparams(
            sa.bindparam("u", type_=pg.ARRAY(sa.Text)),
            sa.bindparam("ri", type_=pg.ARRAY(sa.Text)),
            sa.bindparam("st", type_=pg.ARRAY(sa.Text)),
        )
        for chunk in chunks(refs, BATCH_SIZE):
            await conn.execute(stmt, {
                "u": [r[0] for r in chunk], "ri": [r[1] for r in chunk],
                "st": [r[2] for r in chunk],
            })
    if hist_keys:
        stmt = sa.text(
            "INSERT INTO _cutover_hist_keys (table_name, orig_key, new_key, unit) "
            "SELECT t, ok::jsonb, nk::jsonb, u FROM unnest(:t, :ok, :nk, :u) AS s(t, ok, nk, u) "
            "ON CONFLICT DO NOTHING"
        ).bindparams(
            sa.bindparam("t", type_=pg.ARRAY(sa.Text)),
            sa.bindparam("ok", type_=pg.ARRAY(sa.Text)),
            sa.bindparam("nk", type_=pg.ARRAY(sa.Text)),
            sa.bindparam("u", type_=pg.ARRAY(sa.Text)),
        )
        for chunk in chunks(hist_keys, BATCH_SIZE):
            await conn.execute(stmt, {
                "t": [r[0] for r in chunk], "ok": [r[1] for r in chunk],
                "nk": [r[2] for r in chunk], "u": [r[3] for r in chunk],
            })


def collect_row_stage(
    table: str,
    orig: Mapping[str, Any],
    row: Mapping[str, Any],
    owned: list[tuple[str, str, str, str]],
    refs: list[tuple[str, str, str]],
    hist_keys: list[tuple[str, str, str, str]],
) -> None:
    """Append a row's registry owner, typed references, and history key to staging buffers."""
    unit = row.get("unit")
    owner_col = GRAPH_ID_OWNERS.get(table)
    if owner_col is not None and unit and row.get(owner_col):
        owned.append((unit, orig[owner_col], row[owner_col], table))
    if unit:
        for ref in extract_references(table, row):
            refs.append((unit, ref, table))
    key_cols = HISTORY_TABLES.get(table)
    if key_cols is not None:
        hist_keys.append((
            table, row_key_json(orig, key_cols), row_key_json(row, key_cols), unit or "",
        ))


async def _read_missing_evidence(
    conn: AsyncConnection,
    missing_by_table: Mapping[str, list[tuple[str, str]]],
) -> dict[tuple[str, str], tuple[str, datetime | None]]:
    details: dict[tuple[str, str], tuple[str, datetime | None]] = {}
    for tname, keys in sorted(missing_by_table.items()):
        table = METADATA.tables.get(tname)
        if table is None or "graph_id" not in table.c or "unit" not in table.c:
            continue
        for chunk in chunks(keys, 2_000):
            rows = (await conn.execute(
                sa.select(table).where(sa.tuple_(table.c.unit, table.c.graph_id).in_(chunk)),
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


async def write_owned_registry(
    source_conn: AsyncConnection, target_conn: AsyncConnection,
) -> tuple[int, list[TombstoneRecord]]:
    """Verify no target registry conflicts and copy owned registry rows in bounded batches."""
    conflict = (await target_conn.execute(sa.text(
        "SELECT o.unit, o.new_id, o.owner_table FROM _cutover_owned_reg o "
        "JOIN registry r ON r.unit = o.unit AND r.id = o.new_id LIMIT 1"
    ))).first()
    if conflict is not None:
        raise GraphImportError(
            "target_conflict",
            f"target registry already holds ({conflict[0]}, {conflict[1]}) for {conflict[2]}",
            details=(f"registry:{conflict[0]}:{conflict[1]}",),
        )
    inserted = 0
    tombstones: list[TombstoneRecord] = []
    last_key: tuple[str, str] | None = None
    while True:
        if last_key is None:
            owned_batch = (await target_conn.execute(sa.text(
                "SELECT unit, orig_id, new_id, owner_table FROM _cutover_owned_reg "
                "ORDER BY unit, new_id LIMIT :lim"
            ), {"lim": BATCH_SIZE})).all()
        else:
            owned_batch = (await target_conn.execute(sa.text(
                "SELECT unit, orig_id, new_id, owner_table FROM _cutover_owned_reg "
                "WHERE (unit, new_id) > (:u, :nid) ORDER BY unit, new_id LIMIT :lim"
            ), {"u": last_key[0], "nid": last_key[1], "lim": BATCH_SIZE})).all()
        if not owned_batch:
            break
        src_regs = await _registry_rows(source_conn, [(r[0], r[1]) for r in owned_batch])
        to_insert: list[dict[str, Any]] = []
        hist_keys: list[tuple[str, str, str, str]] = []
        for unit, orig_id, new_id, owner_table in owned_batch:
            src_reg = src_regs.get((unit, orig_id))
            if src_reg is None:
                raise GraphImportError(
                    "unresolved_reference",
                    f"copied {owner_table} row ({unit}, {orig_id}) has no registry entry in source",
                    details=(f"{owner_table}:{unit}:{orig_id}",),
                )
            reg_row = dict(src_reg)
            reg_row["id"] = new_id
            to_insert.append(reg_row)
            hist_keys.append((
                "registry",
                json.dumps({"id": orig_id, "unit": unit}, sort_keys=True, separators=(",", ":")),
                json.dumps({"id": new_id, "unit": unit}, sort_keys=True, separators=(",", ":")),
                unit,
            ))
            if reg_row["state"] == "tombstoned":
                tombstones.append(TombstoneRecord(
                    unit, new_id, reg_row["table_name"] or owner_table, "source_tombstone",
                ))
        await insert_table_batches(target_conn, REGISTRY, to_insert)
        await stage_metadata(target_conn, (), (), hist_keys)
        inserted += len(to_insert)
        if len(owned_batch) < BATCH_SIZE:
            break
        last_key = (owned_batch[-1][0], owned_batch[-1][2])
    return inserted, tombstones


async def _registry_rows(
    conn: AsyncConnection, keys: Sequence[tuple[str, str]],
) -> dict[tuple[str, str], dict[str, Any]]:
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for chunk in chunks(keys, 2_000):
        found = (await conn.execute(
            sa.select(REGISTRY).where(sa.tuple_(REGISTRY.c.unit, REGISTRY.c.id).in_(chunk)),
        )).mappings().all()
        rows.update({(r["unit"], r["id"]): dict(r) for r in found})
    return rows


async def check_existing_references(
    source_conn: AsyncConnection, target_conn: AsyncConnection,
) -> None:
    """Refuse a reference whose id names another kind or table of row in the target.

    The state may differ: production can have expired or withdrawn what the copy still holds.
    """
    last = ("", "")
    while True:
        batch = (await target_conn.execute(sa.text(
            "SELECT DISTINCT r.unit, r.ref_id, t.kind, t.table_name FROM _cutover_refs r "
            "JOIN registry t ON t.unit = r.unit AND t.id = r.ref_id "
            "WHERE (r.unit, r.ref_id) > (:u, :i) ORDER BY r.unit, r.ref_id LIMIT :lim"
        ), {"u": last[0], "i": last[1], "lim": BATCH_SIZE})).all()
        if not batch:
            return
        source_rows = await _registry_rows(source_conn, [(r[0], r[1]) for r in batch])
        for unit, ref_id, kind, table_name in batch:
            # A translated id is the target's own; pairing already matched its table.
            held = source_rows.get((unit, ref_id))
            if held is None:
                continue
            tables = {held["table_name"], table_name} - {None}
            if held["kind"] != kind or len(tables) > 1:
                raise GraphImportError(
                    "target_conflict",
                    f"target registry holds ({unit}, {ref_id}) as {kind} in {table_name}, "
                    f"source as {held['kind']} in {held['table_name']}",
                    details=(f"registry:{unit}:{ref_id}",),
                )
        last = (batch[-1][0], batch[-1][1])


async def resolve_missing_refs(
    source_conn: AsyncConnection,
    target_conn: AsyncConnection,
    import_now: datetime,
    tombstones: list[TombstoneRecord],
) -> tuple[int, dict[tuple[str, str], dict[str, Any]]]:
    """Resolve references absent from target as tombstones or refuse unresolved references."""
    inserted = 0
    unresolved: list[str] = []
    new_tombstones: dict[tuple[str, str], dict[str, Any]] = {}
    last = ("", "")
    while True:
        missing = (await target_conn.execute(sa.text(
            "SELECT r.unit, r.ref_id, array_agg(r.src_table ORDER BY r.src_table) "
            "FROM _cutover_refs r LEFT JOIN registry t ON t.unit = r.unit AND t.id = r.ref_id "
            "WHERE t.id IS NULL AND (r.unit, r.ref_id) > (:u, :i) "
            "GROUP BY r.unit, r.ref_id ORDER BY r.unit, r.ref_id LIMIT :lim"
        ), {"u": last[0], "i": last[1], "lim": BATCH_SIZE})).all()
        if not missing:
            break
        last = (missing[-1][0], missing[-1][1])
        src_regs = await _registry_rows(source_conn, [(r[0], r[1]) for r in missing])
        evidence_by_table: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for unit, ref_id, src_tables in missing:
            src_reg = src_regs.get((unit, ref_id))
            if src_reg is not None and src_reg["state"] == "tombstoned":
                continue
            reg_table = (src_reg["table_name"] or "") if src_reg is not None else ""
            if TABLE_RULES.get(reg_table) in {"production", "registered_before_import"}:
                evidence_by_table[reg_table].append((unit, ref_id))
            else:
                unresolved.extend(f"{src_table}:{unit}:{ref_id}" for src_table in src_tables)
        if unresolved:
            # Nothing more is written; the rest is read only to name every refusal.
            continue
        evidence = await _read_missing_evidence(source_conn, evidence_by_table)
        rows, hist_keys = [], []
        for unit, ref_id, _ in missing:
            src_reg = src_regs[(unit, ref_id)]
            rk = json.dumps({"id": ref_id, "unit": unit}, sort_keys=True, separators=(",", ":"))
            hist_keys.append(("registry", rk, rk, unit))
            if src_reg["state"] == "tombstoned":
                rows.append(src_reg)
                tombstones.append(TombstoneRecord(
                    unit, ref_id, src_reg["table_name"] or "", "source_tombstone",
                ))
                continue
            digest, occurred_at = evidence.get((unit, ref_id), (None, None))
            reg_row, record = make_missing_evidence_tombstone(
                unit, ref_id, src_reg, digest, occurred_at, import_now,
            )
            rows.append(reg_row)
            new_tombstones[(unit, ref_id)] = reg_row
            tombstones.append(record)
        await insert_table_batches(target_conn, REGISTRY, rows)
        await stage_metadata(target_conn, (), (), hist_keys)
        inserted += len(rows)
    if unresolved:
        raise GraphImportError(
            "unresolved_reference",
            f"{len(unresolved)} unresolved graph reference(s)",
            details=tuple(sorted(unresolved)),
        )
    return inserted, new_tombstones


async def write_imported_tables(
    source_conn: AsyncConnection,
    target_conn: AsyncConnection,
    counts: Mapping[str, TableImportCount],
    selected_audit_pks: Mapping[str, Sequence[Any]],
    by_unit: Mapping[str, Mapping[str, str]],
) -> None:
    """Copy staged rows into target tables in foreign-key-safe order using bounded batches."""
    for name in IMPORT_INSERT_ORDER:
        if counts[name].copied == 0:
            continue
        table = METADATA.tables[name]
        if name in AUDIT_IF_NAMED_TABLES:
            for chunk in chunks(list(selected_audit_pks[name]), 2_000):
                rows = (await source_conn.execute(
                    sa.select(table).where(table.c.id.in_(chunk)),
                )).mappings().all()
                translated = [
                    translate_row_references(name, dict(r), by_unit.get(r["unit"], {}))[0]
                    for r in rows
                ]
                await insert_table_batches(target_conn, table, translated)
            continue
        if name in MERGE_DERIVED_TABLES:
            last_pair: tuple[str, str] | None = None
            while True:
                if last_pair is None:
                    keys = (await target_conn.execute(sa.text(
                        "SELECT unit, orig_id FROM _cutover_owned_reg "
                        "WHERE owner_table = :tbl ORDER BY unit, orig_id LIMIT :lim"
                    ), {"tbl": name, "lim": BATCH_SIZE})).all()
                else:
                    keys = (await target_conn.execute(sa.text(
                        "SELECT unit, orig_id FROM _cutover_owned_reg "
                        "WHERE owner_table = :tbl AND (unit, orig_id) > (:u, :oid) "
                        "ORDER BY unit, orig_id LIMIT :lim"
                    ), {"tbl": name, "u": last_pair[0], "oid": last_pair[1],
                        "lim": BATCH_SIZE})).all()
                if not keys:
                    break
                out_rows: list[dict[str, Any]] = []
                for chunk in chunks([(r[0], r[1]) for r in keys], 2_000):
                    found = (await source_conn.execute(
                        sa.select(table).where(sa.tuple_(table.c.unit, table.c.id).in_(chunk)),
                    )).mappings().all()
                    for orig in found:
                        umap = by_unit.get(orig["unit"], {})
                        row, _ = translate_row_references(name, dict(orig), umap)
                        if name == "edge" and row["id"] in umap:
                            row["id"] = umap[row["id"]]
                        out_rows.append(row)
                await insert_table_batches(target_conn, table, out_rows)
                if len(keys) < BATCH_SIZE:
                    break
                last_pair = (keys[-1][0], keys[-1][1])
            continue
        async for batch in keyset_batches(source_conn, table):
            translated = [
                translate_row_references(name, orig, by_unit.get(orig.get("unit", ""), {}))[0]
                for orig in batch
            ]
            await insert_table_batches(target_conn, table, translated)


async def _collect_and_assign_history_ids(
    source_conn: AsyncConnection, target_conn: AsyncConnection,
) -> None:
    await analyze_temp_tables(target_conn, "_cutover_hist_keys")
    last_hk: tuple[str, str] | None = None
    src_hist_stmt = sa.text(
        "SELECT h.id, h.superseded_by, h.table_name, h.row_key::text AS orig_key "
        "FROM row_history h "
        "JOIN (SELECT t, rk::jsonb AS rk FROM unnest(:t, :k) AS u(t, rk)) k "
        "  ON h.table_name = k.t AND h.row_key = k.rk"
    ).bindparams(
        sa.bindparam("t", type_=pg.ARRAY(sa.Text)),
        sa.bindparam("k", type_=pg.ARRAY(sa.Text)),
    )
    ins_ids_stmt = sa.text(
        "INSERT INTO _cutover_hist_ids (source_id, source_superseded_by, table_name, orig_key) "
        "SELECT s, sb, t, ok::jsonb FROM unnest(:s, :sb, :t, :ok) AS u(s, sb, t, ok) "
        "ON CONFLICT DO NOTHING"
    ).bindparams(
        sa.bindparam("s", type_=pg.ARRAY(sa.BigInteger)),
        sa.bindparam("sb", type_=pg.ARRAY(sa.BigInteger)),
        sa.bindparam("t", type_=pg.ARRAY(sa.Text)),
        sa.bindparam("ok", type_=pg.ARRAY(sa.Text)),
    )
    # `orig_key` alone would sort by the text it is read as, while the page starts by the JSONB:
    # number keys sort differently in the two, so a page would skip rows.
    while True:
        if last_hk is None:
            hk_batch = (await target_conn.execute(sa.text(
                "SELECT k.table_name, k.orig_key::text FROM _cutover_hist_keys k "
                "ORDER BY k.table_name, k.orig_key LIMIT :lim"
            ), {"lim": HISTORY_BATCH_SIZE})).all()
        else:
            hk_batch = (await target_conn.execute(sa.text(
                "SELECT k.table_name, k.orig_key::text FROM _cutover_hist_keys k "
                "WHERE (k.table_name, k.orig_key) > (:t, CAST(:k AS jsonb)) "
                "ORDER BY k.table_name, k.orig_key LIMIT :lim"
            ), {"t": last_hk[0], "k": last_hk[1], "lim": HISTORY_BATCH_SIZE})).all()
        if not hk_batch:
            break
        found = (await source_conn.execute(src_hist_stmt, {
            "t": [r[0] for r in hk_batch], "k": [r[1] for r in hk_batch],
        })).all()
        if found:
            for chunk in chunks(found, BATCH_SIZE):
                await target_conn.execute(ins_ids_stmt, {
                    "s": [int(r[0]) for r in chunk],
                    "sb": [None if r[1] is None else int(r[1]) for r in chunk],
                    "t": [r[2] for r in chunk],
                    "ok": [r[3] for r in chunk],
                })
        if len(hk_batch) < HISTORY_BATCH_SIZE:
            break
        last_hk = (hk_batch[-1][0], hk_batch[-1][1])

    last_sid = -1
    upd_ids_stmt = sa.text(
        "UPDATE _cutover_hist_ids h SET new_id = m.nid "
        "FROM unnest(:s, :n) AS m(sid, nid) WHERE h.source_id = m.sid"
    ).bindparams(
        sa.bindparam("s", type_=pg.ARRAY(sa.BigInteger)),
        sa.bindparam("n", type_=pg.ARRAY(sa.BigInteger)),
    )
    while True:
        sids = list(await target_conn.scalars(sa.text(
            "SELECT source_id FROM _cutover_hist_ids "
            "WHERE source_id > :last ORDER BY source_id ASC LIMIT :lim"
        ), {"last": last_sid, "lim": BATCH_SIZE}))
        if not sids:
            break
        new_ids = list(await target_conn.scalars(
            sa.select(sa.func.nextval(sa.func.pg_get_serial_sequence("row_history", "id")))
            .select_from(sa.func.generate_series(1, len(sids))),
        ))
        await target_conn.execute(upd_ids_stmt, {"s": sids, "n": new_ids})
        if len(sids) < BATCH_SIZE:
            break
        last_sid = sids[-1]
    await analyze_temp_tables(target_conn, "_cutover_hist_ids")


async def write_history(
    source_conn: AsyncConnection,
    target_conn: AsyncConnection,
    new_tombstones: Mapping[tuple[str, str], dict[str, Any]],
    by_unit: Mapping[str, Mapping[str, str]],
) -> int:
    """Copy renumbered `row_history` in old order for staged keys, then close new tombstones."""
    await _collect_and_assign_history_ids(source_conn, target_conn)
    written = 0
    last_sid = -1
    while True:
        plan_batch = (await target_conn.execute(sa.text(
            "SELECT h.source_id, h.new_id, sup.new_id AS new_sup, h.table_name, "
            "       k.new_key, k.unit "
            "FROM _cutover_hist_ids h "
            "JOIN _cutover_hist_keys k ON k.table_name = h.table_name AND k.orig_key = h.orig_key "
            "LEFT JOIN _cutover_hist_ids sup ON sup.source_id = h.source_superseded_by "
            "WHERE h.source_id > :last ORDER BY h.source_id ASC LIMIT :lim"
        ), {"last": last_sid, "lim": HISTORY_BATCH_SIZE})).all()
        if not plan_batch:
            break
        sids = [int(r[0]) for r in plan_batch]
        src_rows = {
            int(r["id"]): dict(r)
            for r in (await source_conn.execute(
                sa.select(
                    ROW_HISTORY.c.id, ROW_HISTORY.c.op, ROW_HISTORY.c.image,
                    ROW_HISTORY.c.recorded_at, ROW_HISTORY.c.superseded_at,
                ).where(ROW_HISTORY.c.id.in_(sids)),
            )).mappings().all()
        }
        payload: list[dict[str, Any]] = []
        for sid, new_id, new_sup, tname, new_key, unit in plan_batch:
            src_row = src_rows[int(sid)]
            image = translate_history_image(tname, src_row["image"], new_key, by_unit.get(unit, {}))
            payload.append({
                "id": int(new_id),
                "table_name": tname,
                "row_key": new_key,
                "op": src_row["op"],
                "image": image,
                "recorded_at": src_row["recorded_at"],
                "superseded_at": src_row["superseded_at"],
                "superseded_by": None if new_sup is None else int(new_sup),
            })
        await insert_table_batches(target_conn, ROW_HISTORY, payload)
        written += len(payload)
        if len(plan_batch) < HISTORY_BATCH_SIZE:
            break
        last_sid = int(plan_batch[-1][0])

    if new_tombstones:
        ordered_keys = sorted(new_tombstones)
        tomb_ids = list(await target_conn.scalars(
            sa.select(sa.func.nextval(sa.func.pg_get_serial_sequence("row_history", "id")))
            .select_from(sa.func.generate_series(1, len(ordered_keys))),
        ))
        tomb_payload: list[dict[str, Any]] = []
        for key, new_id in zip(ordered_keys, tomb_ids, strict=True):
            reg_row = new_tombstones[key]
            rk = {"id": reg_row["id"], "unit": reg_row["unit"]}
            tomb_at = reg_row["tombstoned_at"]
            closed = await target_conn.scalar(
                sa.update(ROW_HISTORY)
                .where(
                    ROW_HISTORY.c.table_name == "registry",
                    ROW_HISTORY.c.row_key == sa.cast(sa.literal(json.dumps(rk)), pg.JSONB),
                    ROW_HISTORY.c.superseded_at.is_(None),
                )
                .values(superseded_at=tomb_at, superseded_by=int(new_id))
                .returning(ROW_HISTORY.c.id),
            )
            tomb_payload.append({
                "id": int(new_id),
                "table_name": "registry",
                "row_key": rk,
                "op": "update" if closed is not None else "insert",
                "image": registry_image(reg_row),
                "recorded_at": tomb_at,
                "superseded_at": None,
                "superseded_by": None,
            })
        await insert_table_batches(target_conn, ROW_HISTORY, tomb_payload)
        written += len(tomb_payload)
    return written


async def advance_sequences(conn: AsyncConnection) -> None:
    """Advance target serial sequences past the highest imported integer ID."""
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
