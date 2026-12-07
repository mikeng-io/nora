"""Rewind a disposable registered eval clone before any subject reads it."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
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
from nora.subject.trial_refusal_triggers import trial_refusal_triggers
from nora.subject.trial_time_gate import future_rows

_GRAPH_TYPES = frozenset({"entity", "claim", "intention", "edge"})
_STORED_GRAPH_SOURCES = ITEM_SOURCES.keys() | AGGREGATE_FAMILIES.keys()
_GRAPH_SOURCES = _STORED_GRAPH_SOURCES | _GRAPH_TYPES


async def _stage(conn: AsyncConnection, at: datetime, template_cut: datetime) -> None:
    """Stage only keys with a historical write after the trial's cut."""
    await conn.execute(sa.text("""
        CREATE TEMP TABLE trial_delta (
            table_name text, row_key jsonb, image jsonb, PRIMARY KEY (table_name, row_key)
        ) ON COMMIT DROP
    """))
    history = ROW_HISTORY.c
    changed = sa.select(history.table_name, history.row_key).where(
        history.table_name == sa.bindparam("family"),
        history.recorded_at > at, history.recorded_at <= template_cut,
    ).distinct().subquery()
    delta = sa.table("trial_delta", sa.column("table_name"), sa.column("row_key"),
                     sa.column("image"))
    await conn.execute(sa.text("""
        CREATE TEMP TABLE trial_graph_delta (
            unit text, id text, source text, PRIMARY KEY (unit, id, source)
        ) ON COMMIT DROP
    """))
    for family in HISTORY_TABLES:
        prior = _history_as_of(family, at).order_by(None).with_only_columns(
            history.row_key, history.image,
        ).subquery()
        insert = sa.insert(delta).from_select(
            ("table_name", "row_key", "image"),
            sa.select(changed.c.table_name, changed.c.row_key, prior.c.image).select_from(
                changed.outerjoin(prior, prior.c.row_key == changed.c.row_key),
            ),
        )
        await conn.execute(insert, {"family": family})
    await conn.execute(sa.text("ANALYZE trial_delta"))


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


async def _prune_backfilled_sources(
    conn: AsyncConnection, table: str, at: datetime, template_cut: datetime,
) -> None:
    """Bound synthesis copies by the assertion time inherited from their source."""
    await conn.execute(sa.text(
        "WITH removed AS ("  # noqa: S608
        f'DELETE FROM "{table}" t USING registry r '
        "WHERE (t.graph_id, t.unit) = (r.id, r.unit) AND r.table_name = :family "
        "AND r.registered_at > :template_cut AND t.asserted_at > :at "
        "RETURNING t.graph_id, t.unit) "
        "INSERT INTO trial_graph_delta (id, unit, source) "
        "SELECT graph_id, unit, :family FROM removed ON CONFLICT DO NOTHING"
    ), {"family": table, "at": at, "template_cut": template_cut})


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


async def _refresh_graph(conn: AsyncConnection) -> None:
    """Evict orphaned projections and reconcile search for changed source images."""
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
    await conn.execute(sa.text("""
        SELECT nora_graph_search_refresh(d.unit, d.id, d.source)
          FROM trial_graph_delta d JOIN registry r ON (r.unit, r.id) = (d.unit, d.id)
    """))


async def _trim(
    conn: AsyncConnection, at: datetime, template_cut: datetime, before_ms: int,
) -> None:
    await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
    await _stage(conn, at, template_cut)
    await _keep_message_registration(conn, template_cut)
    for table in sorted(_GRAPH_SOURCES):
        await _remember_graph_keys(conn, table, at, before_ms)
    await _drop_registry_dependents(conn)
    await conn.execute(sa.text("DELETE FROM stimulus_pending"))
    for table in reversed(copied_tables()):
        if table in _STORED_GRAPH_SOURCES and table in HISTORY_TABLES:
            await _prune_backfilled_sources(conn, table, at, template_cut)
        await _prune(conn, table, at, before_ms)
    changed = set(await conn.scalars(sa.text(
        "SELECT DISTINCT table_name FROM trial_delta WHERE image IS NOT NULL"
    )))
    for table in copied_tables():
        if table in changed:
            await _restore(conn, table)
            await _reset_sequences(conn, table, preserve_position=True)
    await _refresh_graph(conn)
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


async def trim_trial(url: str, before_ms: int, template_cut: datetime) -> None:
    """Commit a verified rewind before composing against the registered clone."""
    at = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=before_ms)
    started = time.monotonic()
    engine = harness_engine(url)
    phase = "trim"
    evidence = current()
    counts: dict[str, int] = {}
    elapsed: float | None = None
    try:
        if at > template_cut:
            raise EvidenceError("trial cut trim: case is later than its registered template")
        async with engine.begin() as conn:
            async with trial_refusal_triggers(conn):
                await _trim(conn, at, template_cut, before_ms)
            elapsed = time.monotonic() - started
            phase = "gate"
            counts = await future_rows(conn, at, before_ms, template_cut)
            violations = {table: count for table, count in counts.items() if count}
            if violations:
                tables = ", ".join(f"{table}={count}" for table, count in violations.items())
                raise EvidenceError(f"trial cut gate: future rows ({tables})")
    except EvidenceError:
        if evidence is not None:
            evidence.record("trial.cut", status="ERROR", phase=phase, future_rows=counts,
                            seconds=elapsed if elapsed is not None else time.monotonic() - started)
        raise
    except (sa.exc.SQLAlchemyError, OSError, TimeoutError) as exc:
        if evidence is not None:
            evidence.record("trial.cut", status="ERROR", phase=phase, future_rows=counts,
                            seconds=elapsed if elapsed is not None else time.monotonic() - started)
        raise EvidenceError(f"trial cut {phase} unavailable ({type(exc).__name__})") from None
    else:
        if evidence is not None:
            evidence.record("trial.cut", status="PASS", seconds=elapsed, future_rows=counts)
    finally:
        await engine.dispose()
