"""Apply graph query revisions under load on disposable Postgres databases."""

import asyncio
import json
import os
import platform
from dataclasses import asdict, dataclass
from statistics import median
from time import monotonic
from uuid import uuid4

import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from nora.app.composition import build_dependencies
from nora.app.lifecycle import close_dependencies
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import (
    alembic_config,
    prepare_graph_query_schema,
)
from nora.subject.sandbox import sandbox_database
from tests.fixtures.graph_query_shapes import (
    HEALTH_ROWS,
    MESSAGE_ROWS,
    REGISTRY_ROWS,
    populate_cutover_fixture,
)
from tests.test_composition import cfg as cfg
from tests.test_composition import owned_dependencies as owned_dependencies

_BASE = "0184_presence_fix_unit"
_WRITER = "nora-graph-cutover-writer"


async def _revision(url, revision):
    await asyncio.to_thread(command.downgrade, alembic_config(url), revision)


async def _compatible_insert(conn, sequence):
    # Strides spread inserts across the existing health and message ID ranges.
    health_slot = 1 + (sequence * 1_002_023) % HEALTH_ROWS
    message_slot = 1 + (sequence * 9_973) % MESSAGE_ROWS
    health_residue = health_slot % 10
    health_unit = 1 if health_residue < 6 else 2 if health_residue < 9 else 3
    key = {
        "receipt": f"writer:{sequence}", "stamp": 1760100000000 + sequence,
        "health": f"health:{health_slot}:concurrent:{sequence}",
        "health_unit": f"cutover-{health_unit}",
        "message": f"message:{message_slot}:concurrent:{sequence}",
        "message_unit": f"cutover-{1 + message_slot % 3}",
    }
    await conn.execute(sa.text("""
        INSERT INTO registry (id, unit, kind)
        VALUES (:health, :health_unit, 'item'), (:message, :message_unit, 'item')
    """), key)
    await conn.execute(sa.text("""
        INSERT INTO source_health (source, scope, event, outcome, at_ms, graph_id, unit)
        VALUES ('presence', 'concurrent', 'poll', 'ok', :stamp, :health, :health_unit)
    """), key)
    await conn.execute(sa.text("""
        INSERT INTO messages (platform, conversation_id, conversation_type, sender_id, body,
                              ts, graph_id, unit, occurred_at)
        VALUES ('signal', 'concurrent', 'group', 'fixture-sender', 'concurrent message', :stamp,
                :message, :message_unit, clock_timestamp())
    """), key)
    await conn.execute(sa.text("""
        INSERT INTO graph_replay_receipt (unit, pass_id, clock, inputs)
        VALUES (:message_unit, :receipt, clock_timestamp(),
                jsonb_build_object(CAST(:message AS text), 'messages'))
    """), key)


async def _insert_after_preparation(url):
    engine = create_sql_engine(url)
    try:
        started = monotonic()
        async with engine.begin() as conn:
            await conn.execute(sa.text(f"SET LOCAL application_name = '{_WRITER}'"))
            await _compatible_insert(conn, 0)
        return monotonic() - started
    finally:
        await engine.dispose()


@dataclass(frozen=True)
class Cutover:
    expansion: float
    backfill: float
    indexes: float
    post_prepare_ready: float
    max_writer_wait: float
    max_writer_transaction: float
    writes: int
    index_progress_samples: int
    replay_unavailable: dict[str, int]
    history_delta: dict[str, int]
    preparation_history_delta: dict[str, int]


async def _writer(url, stop, first, durations):
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text(f"SET application_name = '{_WRITER}'"))
            await conn.commit()
            while not stop.is_set():
                started = monotonic()
                async with conn.begin():
                    await _compatible_insert(conn, len(durations) + 1)
                durations.append(monotonic() - started)
                first.set()
                await asyncio.sleep(0.02)
    finally:
        await engine.dispose()


async def _sample(url, stop):
    engine = create_sql_engine(url)
    worst = 0.0
    started = None
    index_samples = 0
    try:
        async with engine.connect() as conn:
            while not stop.is_set():
                async with conn.begin():
                    rows = (await conn.execute(sa.text("""
                        SELECT a.wait_event_type,
                               coalesce((SELECT max(extract(epoch FROM
                                   clock_timestamp() - waitstart))::float8 FROM pg_locks
                                   WHERE pid = a.pid AND NOT granted), 0) AS lock_wait,
                               EXISTS (SELECT 1 FROM pg_stat_progress_create_index
                                        WHERE datname = current_database()) AS indexing
                          FROM pg_stat_activity a WHERE a.application_name = :writer
                    """), {"writer": _WRITER})).all()
                now = monotonic()
                if any(row.indexing for row in rows):
                    index_samples += 1
                worst = max(worst, *(row.lock_wait for row in rows)) if rows else worst
                if any(row.wait_event_type == "Lock" for row in rows):
                    started = now if started is None else started
                if started is not None:
                    worst = max(worst, now - started)
                    if not any(row.wait_event_type == "Lock" for row in rows):
                        started = None
                await asyncio.sleep(0.01)
        return worst, index_samples
    finally:
        await engine.dispose()


async def _post_prepare_ready(url, cfg, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setenv(cfg.store.database_url_env, url)
        started = monotonic()
        deps = await build_dependencies(cfg)
        try:
            async with deps.audit._engine.connect() as conn:
                assert await conn.scalar(sa.text("SELECT 1")) == 1
                unknown = dict((await conn.execute(sa.text("""
                    SELECT input.key, sum(input.value::integer)::bigint
                      FROM graph_replay_ready_state
                      CROSS JOIN LATERAL jsonb_each_text(unavailable_inputs) input
                     GROUP BY input.key
                """))).all())
            return monotonic() - started, unknown
        finally:
            await close_dependencies(deps)


async def _history_counts(conn):
    return dict((await conn.execute(sa.text("""
        SELECT table_name, count(*) FROM row_history GROUP BY table_name
    """))).all())


async def _run_cutover(url, cfg, monkeypatch, history_before, *, loaded):
    stop, first = asyncio.Event(), asyncio.Event()
    transactions = []
    async with asyncio.TaskGroup() as group:
        if loaded:
            group.create_task(_writer(url, stop, first, transactions))
            sampler = group.create_task(_sample(url, stop))
            await asyncio.wait_for(first.wait(), timeout=10)
        try:
            expand, backfill, indexes, updated = await asyncio.to_thread(
                prepare_graph_query_schema, url,
            )
            assert updated >= REGISTRY_ROWS
            if loaded:
                transactions.append(await _insert_after_preparation(url))
            ready, unknown = await asyncio.to_thread(
                lambda: asyncio.run(_post_prepare_ready(url, cfg, monkeypatch)),
            )
        finally:
            stop.set()
    worst, samples = sampler.result() if loaded else (0.0, 0)
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            history_after = await _history_counts(conn)
    finally:
        await engine.dispose()
    delta = {name: history_after.get(name, 0) - history_before.get(name, 0)
             for name in history_before.keys() | history_after.keys()}
    delta = {name: count for name, count in delta.items() if count}
    writes = len(transactions)
    overlaps = {"registry": 2 * writes, "messages": writes, "source_health": writes}
    preparation_delta = {name: delta.get(name, 0) - overlaps.get(name, 0)
                         for name in delta.keys() | overlaps.keys()}
    return Cutover(expand, backfill, indexes, ready, worst,
                   max(transactions, default=0.0), writes, samples, unknown, delta,
                   {name: count for name, count in preparation_delta.items() if count})


async def test_graph_query_cutover_budget(pg_url, record_property, cfg, monkeypatch):
    await _revision(pg_url, _BASE)
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            await populate_cutover_fixture(conn)
            assert await conn.scalar(sa.text("SELECT count(*) FROM registry")) == REGISTRY_ROWS
            assert await conn.scalar(sa.text("SELECT count(*) FROM source_health")) == HEALTH_ROWS
            history_before = await _history_counts(conn)
            settings = (await conn.execute(sa.text("""
                SELECT name, setting, unit FROM pg_settings
                 WHERE name IN ('server_version', 'shared_buffers', 'work_mem',
                                'maintenance_work_mem', 'max_parallel_maintenance_workers',
                                'block_size', 'effective_cache_size')
                 ORDER BY name
            """))).all()
            database_bytes = await conn.scalar(sa.text(
                "SELECT pg_database_size(current_database())"
            ))
    finally:
        await engine.dispose()

    template = make_url(pg_url).database
    runs = []
    for loaded in (False, True, True, True):
        name = f"cutover_{uuid4().hex}"
        async with sandbox_database(pg_url, template=template, name=name) as url:
            runs.append(await _run_cutover(url, cfg, monkeypatch, history_before, loaded=loaded))
    _, *loaded_runs = runs
    phases = ("expansion", "backfill", "indexes", "post_prepare_ready")
    measurements = {
        phase: [min(values), median(values), max(values)]
        for phase in phases if (values := [getattr(run, phase) for run in loaded_runs])
    }
    receipt = {
        "postgres": [list(row) for row in settings], "runs": [asdict(run) for run in runs],
        "loaded_min_median_max": measurements,
        "machine": platform.machine(), "cpu_count": os.cpu_count(),
        "fixture_database_bytes": database_bytes,
    }
    record_property("graph_query_cutover", json.dumps(receipt))
    print(json.dumps(receipt))  # retained by the named timing gate
    assert all(run.writes > 0 and run.index_progress_samples > 0 for run in loaded_runs)
    assert max(run.post_prepare_ready for run in loaded_runs) <= 300
    assert max(run.max_writer_wait for run in loaded_runs) <= 1
    assert max(run.max_writer_transaction for run in loaded_runs) <= 1
    assert all(not run.preparation_history_delta for run in runs)
    assert all(run.replay_unavailable == {"message_reaction": 20, "message_delete": 20}
               for run in loaded_runs)
