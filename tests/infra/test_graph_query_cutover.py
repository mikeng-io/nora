"""Apply graph query revisions under load on disposable Postgres databases."""

import asyncio
import json
from dataclasses import asdict, dataclass
from statistics import median
from time import monotonic
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import (
    alembic_config,
    current_revision,
    prepare_graph_query_schema,
    run_migrations,
)
from nora.subject.sandbox import sandbox_database
from tests.fixtures.graph_query_shapes import HEALTH_ROWS, REGISTRY_ROWS, populate_cutover_fixture

_BASE = "0184_presence_fix_unit"
_WRITER = "nora-graph-cutover-writer"


async def _revision(url, revision):
    await asyncio.to_thread(command.downgrade, alembic_config(url), revision)


@dataclass(frozen=True)
class Cutover:
    expansion: float
    backfill: float
    indexes: float
    migration_ready: float
    max_writer_wait: float
    max_writer_transaction: float
    writes: int
    index_progress_samples: int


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


async def _run_cutover(url, *, loaded):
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
            started = monotonic()
            await asyncio.to_thread(run_migrations, url)
            ready = monotonic() - started
        finally:
            stop.set()
    worst, samples = sampler.result() if loaded else (0.0, 0)
    return Cutover(expand, backfill, indexes, ready, worst,
                   max(transactions, default=0.0), len(transactions), samples)


async def test_graph_query_cutover_budget(pg_url, record_property):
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
                                'maintenance_work_mem', 'max_parallel_maintenance_workers')
                 ORDER BY name
            """))).all()
    finally:
        await engine.dispose()

    template = make_url(pg_url).database
    runs = []
    for loaded in (False, True, True, True):
        name = f"cutover_{uuid4().hex}"
        async with sandbox_database(pg_url, template=template, name=name) as url:
            runs.append(await _run_cutover(url, loaded=loaded))
    _, *loaded_runs = runs
    phases = ("expansion", "backfill", "indexes", "migration_ready")
    measurements = {
        phase: [min(values), median(values), max(values)]
        for phase in phases if (values := [getattr(run, phase) for run in loaded_runs])
    }
    receipt = {
        "postgres": [list(row) for row in settings], "runs": [asdict(run) for run in runs],
        "loaded_min_median_max": measurements,
    }
    record_property("graph_query_cutover", json.dumps(receipt))
    print(json.dumps(receipt))  # retained by the named timing gate
    assert all(run.writes > 0 and run.index_progress_samples > 0 for run in loaded_runs)
    assert max(run.migration_ready for run in loaded_runs) <= 300
    assert max(run.max_writer_wait for run in loaded_runs) <= 1
    assert max(run.max_writer_transaction for run in loaded_runs) <= 1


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
        await asyncio.to_thread(prepare_graph_query_schema, pg_url)
        assert await asyncio.to_thread(current_revision, pg_url) == "0189_search_scope_index"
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
