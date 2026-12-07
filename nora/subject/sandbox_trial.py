"""Rewind a disposable registered eval clone before any subject reads it."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.history import APPEND_ONLY, CAPTURE_SETTING, HISTORY_TABLES, _history_as_of
from nora.infra.sql.schema import ROW_HISTORY
from nora.infra.sql.snapshot_at import (
    _insert_sql,
    _rebuild_derived,
    _reset_sequences,
    _target_columns,
    copied_tables,
)
from nora.memory import AGGREGATE_FAMILIES, ITEM_SOURCES
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.sandbox_restore import harness_engine
from nora.subject.trial_foreign_keys import apply_delete_actions, require_no_orphans
from nora.subject.trial_time_gate import ClockChecks, cut_parameters, future_predicates, future_rows

_GRAPH_TYPES = frozenset({"entity", "claim", "intention", "edge"})
_STORED_GRAPH_SOURCES = ITEM_SOURCES.keys() | AGGREGATE_FAMILIES.keys()
_GRAPH_SOURCES = _STORED_GRAPH_SOURCES | _GRAPH_TYPES
_DELTA = sa.table("trial_delta", sa.column("table_name"), sa.column("row_key"), sa.column("image"))


async def _stage(conn: AsyncConnection, at: datetime, template_cut: datetime) -> None:
    """Stage prior images and known births for keys written in the rewind interval."""
    await conn.execute(sa.text("""
        CREATE TEMP TABLE trial_delta (
            table_name text, row_key jsonb, image jsonb, PRIMARY KEY (table_name, row_key)
        ) ON COMMIT DROP
    """))
    history = ROW_HISTORY.c
    changed = sa.select(
        history.table_name, history.row_key,
        sa.func.bool_or(history.op.in_(("insert", "backfill"))).label("born_in_gap"),
    ).where(
        history.table_name == sa.bindparam("family"),
        history.recorded_at > at, history.recorded_at <= template_cut,
    ).group_by(history.table_name, history.row_key).subquery()
    await conn.execute(sa.text("""
        CREATE TEMP TABLE trial_graph_delta (
            unit text, id text, source text, PRIMARY KEY (unit, id, source)
        ) ON COMMIT DROP
    """))
    for family in HISTORY_TABLES:
        prior = _history_as_of(family, at).order_by(None).with_only_columns(
            history.row_key, history.image,
        ).subquery()
        insert = sa.insert(_DELTA).from_select(
            ("table_name", "row_key", "image"),
            sa.select(changed.c.table_name, changed.c.row_key, prior.c.image).select_from(
                changed.outerjoin(prior, prior.c.row_key == changed.c.row_key),
            ).where(sa.or_(prior.c.image.is_not(None), changed.c.born_in_gap)),
        )
        await conn.execute(insert, {"family": family})


async def _stage_clock_updates(
    conn: AsyncConnection, clocks: dict[tuple[str, str], ClockChecks],
    at: datetime, params: dict[str, object],
) -> None:
    """Find earlier images for retained rows with future clocks outside the history interval."""
    history = ROW_HISTORY.c
    for family, keys in HISTORY_TABLES.items():
        checks = clocks.get(("public", family))
        if checks is None or not checks.updates:
            continue
        table = sa.table(family, *(sa.column(key) for key in keys))
        fields = [field for key in keys for field in (sa.literal_column(f"'{key}'"), table.c[key])]
        row_key = sa.func.jsonb_build_object(*fields)
        staged = sa.select(_DELTA.c.row_key).where(
            _DELTA.c.table_name == family, _DELTA.c.row_key == row_key,
        ).exists()
        candidates = sa.select(row_key.label("row_key")).where(
            sa.text(checks.update_only()), ~staged,
        ).subquery()
        prior = (
            _history_as_of(family, at)
            .with_only_columns(history.image)
            .where(history.row_key == candidates.c.row_key)
            .correlate(candidates)
            .order_by(None)
            .order_by(history.recorded_at.desc(), history.id.desc())
            .limit(1)
            .lateral()
        )
        images = sa.select(sa.literal(family), candidates.c.row_key, prior.c.image).select_from(
            candidates.join(prior, sa.true()),
        )
        await conn.execute(pg_insert(_DELTA).from_select(
            ("table_name", "row_key", "image"), images,
        ).on_conflict_do_nothing(), params)


async def _keep_message_registration(conn: AsyncConnection, template_cut: datetime) -> None:
    """Reuse a backfill placement when all of its inputs match the prior message."""
    await conn.execute(sa.text("""
        UPDATE trial_delta d SET image = d.image || jsonb_build_object(
            'graph_id', m.graph_id, 'unit', m.unit, 'origin_room', m.origin_room,
            'identities', m.identities, 'occurred_at', m.occurred_at,
            'asserted_at', m.asserted_at, 'valid_from', m.valid_from
        )
          FROM messages m JOIN registry r ON (r.id, r.unit) = (m.graph_id, m.unit)
         WHERE d.table_name = 'messages' AND m.id = CAST(d.row_key->>'id' AS integer)
           AND d.image IS NOT NULL AND d.image->>'graph_id' IS NULL
           AND r.registered_at > :template_cut AND r.state = 'live'
           AND (d.image->>'platform', d.image->>'conversation_id', d.image->>'ts',
                d.image->>'created_at', d.image->>'person_id')
               IS NOT DISTINCT FROM
               (m.platform, m.conversation_id, CAST(m.ts AS text), m.created_at, m.person_id)
    """), {"template_cut": template_cut})


def _key_match(table: str) -> str:
    keys = [f't."{key}" = k."{key}"' for key in HISTORY_TABLES[table]]
    if table == "presence_places":
        # The legacy unscoped placement uses NULL in its NULLS NOT DISTINCT key.
        keys[-1] = "t.unit IS NOT DISTINCT FROM k.unit"
    return " AND ".join(keys)


async def _prune(conn: AsyncConnection, table: str, at: datetime, before_ms: int) -> None:
    """Delete after-cut inserts in reverse foreign-key order."""
    if table in APPEND_ONLY:
        column = APPEND_ONLY[table]
        await conn.execute(sa.text(
            f'DELETE FROM "{table}" WHERE "{column}" > :at'  # noqa: S608
        ), {"at": at})
        return

    if table == "messages":
        # The transcript cut also bounds the platform timestamp (snapshot._transcript).
        await conn.execute(sa.text(
            "UPDATE trial_delta SET image = NULL WHERE table_name = 'messages' "
            "AND CAST(image->>'ts' AS bigint) > :before_ms"
        ), {"before_ms": before_ms})
    matches = _key_match(table)
    await conn.execute(sa.text(
        f'DELETE FROM "{table}" t USING trial_delta d, '  # noqa: S608
        f'jsonb_populate_record(NULL::"{table}", d.row_key) k '
        f'WHERE d.table_name = :family AND d.image IS NULL AND {matches}'
    ), {"family": table})
    if table == "messages":
        await conn.execute(sa.text("DELETE FROM messages WHERE ts > :before_ms"),
                           {"before_ms": before_ms})


async def _prune_clock_rows(
    conn: AsyncConnection, clocks: dict[tuple[str, str], ClockChecks], params: dict[str, object],
) -> None:
    """Remove rows whose native creation clocks put their birth beyond the cut."""
    for table in reversed(copied_tables()):
        checks = clocks.get(("public", table))
        if checks is None or not checks.creation:
            continue
        predicate = " OR ".join(checks.creation)
        if table in _GRAPH_SOURCES:
            key = "id" if table in _GRAPH_TYPES else "graph_id"
            await conn.execute(sa.text(
                f'WITH removed AS (DELETE FROM "{table}" WHERE {predicate} '  # noqa: S608
                f'RETURNING {key} AS id, unit) '
                'INSERT INTO trial_graph_delta (id, unit, source) '
                'SELECT id, unit, :family FROM removed WHERE id IS NOT NULL AND unit IS NOT NULL '
                'ON CONFLICT DO NOTHING'
            ), params | {"family": table})
        else:
            await conn.execute(sa.text(
                f'DELETE FROM "{table}" WHERE {predicate}'  # noqa: S608
            ), params)


async def _restore(conn: AsyncConnection, table: str) -> None:
    """Reinstate prior images using the snapshot's defaults and parent guards."""
    columns = await _target_columns(conn, table)
    keys = HISTORY_TABLES[table]
    conflict = ", ".join(f'"{key}"' for key in keys)
    values = ", ".join(f'"{name}" = excluded."{name}"' for name, _, _ in columns
                       if name not in keys)
    images = "(SELECT image FROM trial_delta WHERE table_name = :family AND image IS NOT NULL) j"
    sql = _insert_sql(table, columns, images=images)
    await conn.execute(sa.text(
        f"{sql} ON CONFLICT ({conflict}) DO UPDATE SET {values}"
    ), {"family": table})


async def _remember_graph_keys(
    conn: AsyncConnection, table: str, at: datetime, before_ms: int,
) -> None:
    """Capture changed graph keys from both sides so stale projections can be refreshed."""
    identity = "id" if table in _GRAPH_TYPES else "graph_id"
    if table in APPEND_ONLY:
        clock = APPEND_ONLY[table]
        await conn.execute(sa.text(
            "INSERT INTO trial_graph_delta (unit, id, source) "  # noqa: S608
            f'SELECT unit, graph_id, :family FROM "{table}" '
            f'WHERE "{clock}" > :at AND graph_id IS NOT NULL ON CONFLICT DO NOTHING'
        ), {"family": table, "at": at})
        return
    matches = _key_match(table)
    extra = " UNION SELECT unit, graph_id FROM messages WHERE ts > :before_ms" if (
        table == "messages"
    ) else ""
    await conn.execute(sa.text(
        "INSERT INTO trial_graph_delta (unit, id, source) "  # noqa: S608
        "SELECT unit, id, :family FROM ("
        f'SELECT t.unit, t."{identity}" AS id FROM trial_delta d, '
        f'jsonb_populate_record(NULL::"{table}", d.row_key) k JOIN "{table}" t ON {matches} '
        "WHERE d.table_name = :family "
        f'UNION SELECT d.image->>\'unit\', d.image->>\'{identity}\' FROM trial_delta d '
        f"WHERE d.table_name = :family{extra}"
        ") keys WHERE unit IS NOT NULL AND id IS NOT NULL ON CONFLICT DO NOTHING"
    ), {"family": table, "before_ms": before_ms})


async def _drop_registry_dependents(conn: AsyncConnection) -> None:
    # Search has a non-cascading FK. The ready projection has no FK.
    for table in ("graph_search", "graph_replay_ready_input"):
        await conn.execute(sa.text(
            f'DELETE FROM "{table}" p USING trial_delta d '  # noqa: S608
            "WHERE d.table_name = 'registry' AND d.image IS NULL "
            "AND (p.unit, p.graph_id) = (d.row_key->>'unit', d.row_key->>'id')"
        ))


async def _prune_graph(conn: AsyncConnection) -> None:
    """Evict registry and projection entries for removed source rows."""
    for table in sorted(_STORED_GRAPH_SOURCES):
        # Backfill registry rows were written during template build. An orphan of
        # a trimmed source has no independent historical fact to preserve.
        await conn.execute(sa.text(
            "INSERT INTO trial_delta (table_name, row_key) "  # noqa: S608
            "SELECT 'registry', jsonb_build_object('id', d.id, 'unit', d.unit) "
            "FROM trial_graph_delta d WHERE d.source = :family AND EXISTS ("
            "SELECT FROM registry r WHERE (r.id, r.unit) = (d.id, d.unit) "
            "AND r.state = 'live' AND r.table_name = d.source) AND NOT EXISTS ("
            f'SELECT FROM "{table}" t WHERE (t.graph_id, t.unit) = (d.id, d.unit)) '
            "ON CONFLICT DO NOTHING"
        ), {"family": table})
    await _drop_registry_dependents(conn)
    await conn.execute(sa.text("""
        DELETE FROM registry r USING trial_delta d
        WHERE d.table_name = 'registry' AND d.image IS NULL
          AND (r.id, r.unit) = (d.row_key->>'id', d.row_key->>'unit')
    """))


async def _refresh_graph(conn: AsyncConnection) -> None:
    # The search writer uses an origin trigger to fill denormalized lineage.
    await conn.execute(sa.text("""
        SELECT nora_graph_search_refresh(d.unit, d.id, d.source)
          FROM trial_graph_delta d JOIN registry r ON (r.unit, r.id) = (d.unit, d.id)
    """))


async def _trim(
    conn: AsyncConnection, at: datetime, template_cut: datetime, before_ms: int,
    *, registration_cut: datetime | None = None,
) -> None:
    await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
    registration_cut = registration_cut or template_cut
    clocks = await future_predicates(conn)
    params = cut_parameters(at, before_ms, registration_cut)
    await _stage(conn, at, template_cut)
    await _stage_clock_updates(conn, clocks, at, params)
    await conn.execute(sa.text("ANALYZE trial_delta"))
    await _keep_message_registration(conn, registration_cut)
    for table in sorted(_GRAPH_SOURCES):
        await _remember_graph_keys(conn, table, at, before_ms)
    await _drop_registry_dependents(conn)
    await conn.execute(sa.text("DELETE FROM stimulus_pending"))
    for table in reversed(copied_tables()):
        await _prune(conn, table, at, before_ms)
    changed = set(await conn.scalars(sa.text(
        "SELECT DISTINCT table_name FROM trial_delta WHERE image IS NOT NULL"
    )))
    for table in copied_tables():
        if table in changed:
            await _restore(conn, table)
            await _reset_sequences(conn, table, preserve_position=True)
    await _prune_clock_rows(conn, clocks, params)
    await apply_delete_actions(conn)
    await _prune_graph(conn)
    history = ROW_HISTORY.c
    await conn.execute(sa.delete(ROW_HISTORY).where(sa.or_(
        history.recorded_at > at,
        sa.and_(
            history.table_name == "messages",
            sa.cast(history.image["ts"].as_string(), sa.BigInteger) > before_ms,
        ),
    )))
    await conn.execute(sa.update(ROW_HISTORY).where(ROW_HISTORY.c.superseded_at > at).values(
        superseded_at=None, superseded_by=None,
    ))
    await _rebuild_derived(conn)


def _moment(before_ms: int) -> datetime:
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=before_ms)


async def _gate(
    conn: AsyncConnection, at: datetime, before_ms: int, registration_cut: datetime,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    unreverted: dict[str, int] = {}
    try:
        counts, unreverted = await future_rows(conn, at, before_ms, registration_cut)
        failures = [f"{table}={count}" for table, count in counts.items() if count]
        if failures:
            detail = ", ".join(f"{table}={count}" for table, count in unreverted.items())
            suffix = f"; unreverted updates ({detail})" if detail else ""
            raise EvidenceError(f"trial cut gate: future rows ({', '.join(failures)}){suffix}")
        await require_no_orphans(conn)
    except EvidenceError:
        if (evidence := current()) is not None:
            evidence.record("trial.cut", status="ERROR", phase="gate", future_rows=counts,
                            unreverted_updates=unreverted)
        raise
    return counts


async def verify_trial_cut(url: str, before_ms: int, registration_cut: datetime) -> None:
    """Read-only temporal and relational checks before subject composition."""
    engine = harness_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("SET TRANSACTION READ ONLY"))
            counts = await _gate(conn, _moment(before_ms), before_ms, registration_cut)
    except (sa.exc.SQLAlchemyError, OSError, TimeoutError) as exc:
        if (evidence := current()) is not None:
            evidence.record("trial.cut", status="ERROR", phase="gate")
        raise EvidenceError(f"trial cut gate unavailable ({type(exc).__name__})") from None
    finally:
        await engine.dispose()
    if (evidence := current()) is not None:
        evidence.record("trial.cut", status="PASS", future_rows=counts, fk_orphans=0)


async def trim_trial(
    url: str, before_ms: int, template_cut: datetime, *, registration_cut: datetime | None = None,
) -> float:
    """Commit a verified rewind of a disposable clone and return trim seconds."""
    name = make_url(url).database or ""
    if not re.fullmatch(r"(?:nora_e6_(?:trial|template)_(?:[0-9a-f]{12}_){2}|.+_sb_)[0-9a-f]{12}",
                        name):
        raise EvidenceError("trial cut trim requires a disposable eval clone")
    at = _moment(before_ms)
    if at > template_cut:
        raise EvidenceError("trial cut trim: case is later than its template")
    registration_cut = registration_cut or template_cut
    started = time.monotonic()
    engine = harness_engine(url)
    phase = "replication role"
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
            phase = "trim"
            await _trim(conn, at, template_cut, before_ms, registration_cut=registration_cut)
            phase = "replication role"
            await conn.execute(sa.text("SET LOCAL session_replication_role = origin"))
            phase = "graph refresh"
            await _refresh_graph(conn)
            elapsed = time.monotonic() - started
            phase = "gate"
            counts = await _gate(conn, at, before_ms, registration_cut)
    except (sa.exc.SQLAlchemyError, OSError, TimeoutError) as exc:
        if (evidence := current()) is not None:
            evidence.record("trial.cut", status="ERROR", phase=phase,
                            seconds=time.monotonic() - started)
        raise EvidenceError(f"trial cut {phase} unavailable ({type(exc).__name__})") from None
    finally:
        await engine.dispose()
    if (evidence := current()) is not None:
        evidence.record("trial.cut", status="PASS", seconds=elapsed,
                        future_rows=counts, fk_orphans=0)
    return elapsed
