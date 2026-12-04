"""Apply graph query revisions under load on disposable Postgres databases."""

import asyncio
import json
import os
import platform
from dataclasses import asdict, dataclass
from statistics import median
from time import monotonic
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from nora.app.composition import build_dependencies
from nora.app.lifecycle import close_dependencies
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import (
    alembic_config,
    current_revision,
    prepare_graph_query_schema,
    run_migrations,
)
from nora.subject.sandbox import sandbox_database
from tests.fixtures.graph_query_shapes import HEALTH_ROWS, REGISTRY_ROWS, populate_cutover_fixture
from tests.test_composition import cfg as cfg
from tests.test_composition import owned_dependencies as owned_dependencies

_BASE = "0184_presence_fix_unit"
_WRITER = "nora-graph-cutover-writer"


async def _revision(url, revision):
    await asyncio.to_thread(command.downgrade, alembic_config(url), revision)


@dataclass(frozen=True)
class Cutover:
    expansion: float
    backfill: float
    indexes: float
    application_ready: float
    max_writer_wait: float
    max_writer_transaction: float
    writes: int
    index_progress_samples: int
    replay_unavailable: int


async def _writer(url, stop, first, durations):
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text(f"SET application_name = '{_WRITER}'"))
            await conn.commit()
            while not stop.is_set():
                started = monotonic()
                async with conn.begin():
                    # A compatible writer can touch existing registered data while the
                    # nullable column is being expanded and the old rows are backfilled.
                    await conn.execute(sa.text("""
                        UPDATE source_health SET detail = 'concurrent synthetic write'
                         WHERE id = 1
                    """))
                    await conn.execute(sa.text("""
                        UPDATE registry SET occurred_at = clock_timestamp()
                         WHERE id = 'health:1' AND unit = 'cutover-1'
                    """))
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
                               EXISTS (SELECT 1 FROM pg_stat_progress_create_index
                                        WHERE datname = current_database()) AS indexing
                          FROM pg_stat_activity a WHERE a.application_name = :writer
                    """), {"writer": _WRITER})).all()
                now = monotonic()
                if any(row.indexing for row in rows):
                    index_samples += 1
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


async def _application_ready(url, cfg, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setenv(cfg.store.database_url_env, url)
        started = monotonic()
        deps = await build_dependencies(cfg)
        try:
            async with deps.audit._engine.connect() as conn:
                assert await conn.scalar(sa.text("SELECT 1")) == 1
                unknown = await conn.scalar(sa.text(
                    "SELECT sum(unavailable_inputs)::bigint FROM graph_replay_ready_state"
                ))
            return monotonic() - started, unknown
        finally:
            await close_dependencies(deps)


async def _run_cutover(url, cfg, monkeypatch, *, loaded):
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
            assert updated == REGISTRY_ROWS
            ready, unknown = await asyncio.to_thread(
                lambda: asyncio.run(_application_ready(url, cfg, monkeypatch)),
            )
        finally:
            stop.set()
    worst, samples = sampler.result() if loaded else (0.0, 0)
    return Cutover(expand, backfill, indexes, ready, worst,
                   max(transactions, default=0.0), len(transactions), samples, unknown)


async def test_graph_query_cutover_budget(pg_url, record_property, cfg, monkeypatch):
    await _revision(pg_url, _BASE)
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            await populate_cutover_fixture(conn)
            assert await conn.scalar(sa.text("SELECT count(*) FROM registry")) == REGISTRY_ROWS
            assert await conn.scalar(sa.text("SELECT count(*) FROM source_health")) == HEALTH_ROWS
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
            runs.append(await _run_cutover(url, cfg, monkeypatch, loaded=loaded))
    _, *loaded_runs = runs
    phases = ("expansion", "backfill", "indexes", "application_ready")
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
    assert max(run.application_ready for run in loaded_runs) <= 300
    assert max(run.max_writer_wait for run in loaded_runs) <= 1
    assert all(run.replay_unavailable == 40 for run in loaded_runs)


async def test_graph_query_cutover_order(pg_url):
    await _revision(pg_url, _BASE)
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("LOCK TABLE registry IN ROW SHARE MODE"))
            started = monotonic()
            with pytest.raises(sa.exc.OperationalError, match="lock timeout"):
                await asyncio.to_thread(prepare_graph_query_schema, pg_url)
            assert monotonic() - started < 5
        assert await asyncio.to_thread(current_revision, pg_url) == _BASE
        await _cancel_concurrent_index(engine, pg_url)
        await asyncio.to_thread(prepare_graph_query_schema, pg_url)
        assert await asyncio.to_thread(current_revision, pg_url) == "0191_replay_membership"
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "INSERT INTO registry (id, unit, kind) VALUES ('late', 'cutover-1', 'entity')"
            ))
            await conn.execute(sa.text("""
                INSERT INTO entity (id, unit, kind, basis, state, name, exposure, writer)
                VALUES ('late', 'cutover-1', 'entity', 'computed', 'admitted',
                        'Synthetic entity', 'internal', 'fixture')
            """))
        with pytest.raises(RuntimeError, match="1 missing routes"):
            await asyncio.to_thread(run_migrations, pg_url)
        assert (await asyncio.to_thread(prepare_graph_query_schema, pg_url))[-1] == 1
        await asyncio.to_thread(run_migrations, pg_url)
        async with engine.connect() as conn:
            assert await conn.scalar(sa.text(
                "SELECT table_name FROM registry WHERE id = 'late' AND unit = 'cutover-1'"
            )) == "entity"
    finally:
        await engine.dispose()


async def _cancel_concurrent_index(engine, url):
    await asyncio.to_thread(command.upgrade, alembic_config(url), "0185_registry_route")
    async with engine.begin() as writer:
        await writer.execute(sa.text("LOCK TABLE messages IN ROW EXCLUSIVE MODE"))
        build = asyncio.create_task(asyncio.to_thread(
            command.upgrade, alembic_config(url), "0186_query_access",
        ))
        try:
            async with asyncio.timeout(5), engine.connect() as observer:
                while True:
                    async with observer.begin():
                        pid = await observer.scalar(sa.text("""
                            SELECT pid FROM pg_stat_progress_create_index
                             WHERE datname = current_database()
                               AND relid = 'messages'::regclass LIMIT 1
                        """))
                        if pid is not None:
                            assert await observer.scalar(sa.select(sa.func.pg_cancel_backend(pid)))
                            break
                    if build.done():
                        build.result()
                        pytest.fail("the online index finished while its writer was held")
                    await asyncio.sleep(0.01)
        finally:
            with pytest.raises(sa.exc.OperationalError, match="canceling statement"):
                await build
    async with engine.connect() as conn:
        assert await conn.scalar(sa.text("""
            SELECT indisvalid FROM pg_index
             WHERE indexrelid = to_regclass('idx_q_messages_graph')
        """)) is False
