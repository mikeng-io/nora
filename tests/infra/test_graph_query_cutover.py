"""Apply graph query revisions under load on disposable Postgres databases."""

import asyncio
import json
import logging
import os
import platform
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from statistics import median
from time import monotonic
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from nora.app.composition import build_dependencies
from nora.app.lifecycle import close_dependencies
from nora.infra.sql import migrations_runner
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import (
    alembic_config,
    prepare_claim_revocations,
    prepare_graph_query_schema,
)
from nora.memory.adapters.query_engine_search import vector_ids
from nora.memory.domain.query_engine import GraphReadTime
from nora.memory.domain.retrieval import RetrievalScope
from nora.subject.sandbox import sandbox_database
from tests.fixtures.graph_query_measurements import (
    _executed_plan,
    _nodes,
    _plan_work,
    _statement_count,
)
from tests.fixtures.graph_query_provenance import graph_query_provenance as graph_query_provenance
from tests.fixtures.graph_query_shapes import (
    HEALTH_ROWS,
    MESSAGE_ROWS,
    REGISTRY_ROWS,
    populate_cutover_fixture,
)
from tests.fixtures.graph_query_templates import (
    persistent_fixture_url,
    populated_template,
    retained_template,
)
from tests.test_composition import cfg as cfg
from tests.test_composition import owned_dependencies as owned_dependencies

_BASE = "0184_presence_fix_unit"
_WRITER = "nora-graph-cutover-writer"

pytestmark = pytest.mark.usefixtures("graph_query_provenance")


async def _revision(url, revision):
    await asyncio.to_thread(command.downgrade, alembic_config(url), revision)


async def _compatible_insert(conn, sequence, timings=None):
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
        "claim": f"claim:{message_slot}:concurrent:{sequence}",
    }
    statements = (
        ("registry", """
            INSERT INTO registry (id, unit, kind)
            VALUES (:health, :health_unit, 'item'), (:message, :message_unit, 'item'),
                   (:claim, :message_unit, 'claim')
        """),
        ("source_health", """
            INSERT INTO source_health (source, scope, event, outcome, at_ms, graph_id, unit)
            VALUES ('presence', 'concurrent', 'poll', 'ok', :stamp, :health, :health_unit)
        """),
        ("messages", """
            INSERT INTO messages (platform, conversation_id, conversation_type, sender_id, body,
                                  ts, graph_id, unit, occurred_at)
            VALUES ('signal', 'concurrent', 'group', 'fixture-sender', 'concurrent message', :stamp,
                    :message, :message_unit, clock_timestamp())
        """),
        ("claim", """
            INSERT INTO claim (id, unit, kind, basis, state, writer, reasoning, confidence,
                               part, exposure, content, identities)
            VALUES (:claim, :message_unit, 'claim', 'inferred', 'live', 'cutover-writer',
                    'told', 'low', 'fact', 'internal', '{"text":"concurrent claim"}',
                    ARRAY['fixture-author'])
        """),
        ("legacy_message_search", """
            DELETE FROM graph_search WHERE graph_id = :message AND unit = :message_unit
        """),
        ("graph_replay_receipt", """
            INSERT INTO graph_replay_receipt (unit, pass_id, clock, inputs)
            VALUES (:message_unit, :receipt, clock_timestamp(),
                    jsonb_build_object(CAST(:message AS text), 'messages'))
        """),
    )
    await _write_steps(conn, key, statements, timings)


async def _write_steps(conn, values, statements, timings):
    for step, statement in statements:
        started = monotonic()
        await conn.execute(sa.text(statement), values)
        if timings is not None:
            timings[step] = monotonic() - started


async def _loaded_insert(conn, sequence, timings=None):
    message_slot = 1 + (sequence * 9_973) % MESSAGE_ROWS
    keys = {
        "message": f"message:{message_slot}:concurrent:{sequence}",
        "message_unit": f"cutover-{1 + message_slot % 3}",
        "claim": f"claim:concurrent:{sequence}",
        "edge": f"edge:concurrent:{sequence}",
        "forget": f"forget:concurrent:{sequence}",
    }
    await _write_steps(conn, keys, (("claim_unit", """
        SELECT pg_advisory_xact_lock(hashtextextended(CAST(:message_unit AS text), 190193))
    """),), timings)
    await _compatible_insert(conn, sequence, timings)
    statements = (
        ("registry_graph", """
            INSERT INTO registry (id, unit, kind)
            VALUES (:claim, :message_unit, 'claim'), (:edge, :message_unit, 'edge'),
                   (:forget, :message_unit, 'item')
        """),
        ("claim", """
            INSERT INTO claim (id, unit, kind, basis, state, writer, reasoning, confidence,
                               part, exposure, content, identities)
            VALUES (:claim, :message_unit, 'claim', 'inferred', 'live', 'cutover-writer',
                    'told', 'low', 'fact', 'internal', '{"text":"concurrent claim"}',
                    ARRAY['fixture-author'])
        """),
        ("edge", """
            INSERT INTO edge (id, unit, kind, basis, state, writer, exposure, type, src_id, dst_id)
            VALUES (:edge, :message_unit, 'edge', 'computed', 'live', 'cutover-writer',
                    'internal', 'cites', :claim, :message)
        """),
        ("claim_hide", """
            UPDATE claim SET state = 'hidden' WHERE id = :claim AND unit = :message_unit
        """),
        ("forget_request", """
            INSERT INTO forget_request (graph_id, unit, author, identities, targets, delete_now)
            VALUES (:forget, :message_unit, 'fixture-author', ARRAY['fixture-author'],
                    ARRAY[CAST(:claim AS text)], false)
        """),
    )
    await _write_steps(conn, keys, statements, timings)


async def _insert_after_preparation(url):
    engine = create_sql_engine(url)
    try:
        started = monotonic()
        async with engine.begin() as conn:
            await conn.execute(sa.text(f"SET LOCAL application_name = '{_WRITER}'"))
            await _loaded_insert(conn, 0)
        return monotonic() - started
    finally:
        await engine.dispose()


@dataclass(frozen=True)
class Cutover:
    expansion: float
    backfill: float
    indexes: float
    analyze: float
    post_prepare_ready: float
    from_0184_to_ready: float
    max_writer_wait: float
    max_writer_transaction: float
    writes: int
    index_progress_samples: int
    replay_unavailable: dict[str, int]
    history_delta: dict[str, int]
    preparation_history_delta: dict[str, int]
    worst_writer: dict[str, object]
    vector_seed: dict[str, object]
    online_ddl_retries: dict[str, int]
    batch_sizes: dict[str, list[int]]
    batch_halvings: dict[str, int]


@dataclass
class WriterTransaction:
    source: str
    seconds: float = 0.0
    steps: dict[str, float] = field(default_factory=dict)
    waits: set[str] = field(default_factory=set)
    indexes: set[str] = field(default_factory=set)


@dataclass
class WriterStats:
    current: WriterTransaction | None = None
    worst: WriterTransaction = field(default_factory=lambda: WriterTransaction("idle"))
    writes: int = 0
    pid: int | None = None

    def record(self, transaction: WriterTransaction) -> None:
        self.writes += 1
        if transaction.seconds > self.worst.seconds:
            self.worst = transaction


async def _writer(url, stop, first, stats, *, write=_loaded_insert):
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text(f"SET application_name = '{_WRITER}'"))
            stats.pid = await conn.scalar(sa.text("SELECT pg_backend_pid()"))
            await conn.commit()
            while not stop.is_set():
                transaction = WriterTransaction("continuous")
                stats.current = transaction
                started = monotonic()
                async with conn.begin():
                    await write(conn, stats.writes + 1, transaction.steps)
                    committing = monotonic()
                finished = monotonic()
                stats.current = None
                transaction.steps["commit"] = finished - committing
                transaction.seconds = finished - started
                stats.record(transaction)
                first.set()
                await asyncio.sleep(0.02)
    finally:
        await engine.dispose()


async def _sample(url, stop, stats):
    engine = create_sql_engine(url)
    worst = 0.0
    started = None
    index_samples = 0
    try:
        async with engine.connect() as conn:
            while not stop.is_set():
                active = stats.current
                async with conn.begin():
                    rows = (await conn.execute(sa.text("""
                        SELECT a.pid, a.wait_event_type, a.wait_event,
                               coalesce((SELECT max(extract(epoch FROM
                                   clock_timestamp() - waitstart))::float8 FROM pg_locks
                                   WHERE pid = a.pid AND NOT granted), 0) AS lock_wait,
                               ARRAY(SELECT p.relid::regclass::text || ': ' || p.phase
                                       FROM pg_stat_progress_create_index p
                                      WHERE p.datname = current_database()) AS indexes
                          FROM pg_stat_activity a WHERE a.application_name = :writer
                    """), {"writer": _WRITER})).all()
                now = monotonic()
                if any(row.indexes for row in rows):
                    index_samples += 1
                if active is not None and active is stats.current:
                    for row in rows:
                        if row.pid != stats.pid:
                            continue
                        if row.wait_event_type is not None:
                            active.waits.add(f"{row.wait_event_type}:{row.wait_event}")
                        active.indexes.update(row.indexes)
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


async def _prepared_vector_plan(engine):
    unit = "cutover-1"
    room = "signal:generated-cutover-1"
    scope = RetrievalScope(unit, room, False, frozenset(), frozenset(), None, {},
                           search_rooms=frozenset({room}))
    time = GraphReadTime(datetime.now(UTC))
    vector = [1.0, *([0.0] * 2047)]
    async with engine.begin() as conn:
        with _statement_count(engine) as statements:
            candidates = await vector_ids(
                conn, unit, time, scope, "generated", vector, 12,
            )
        assert candidates.ids
        approximate = candidates.exceeded
        plans = [await _executed_plan(conn, sql, args) for sql, args in statements
                 if "FROM graph_search" in sql]
        assert plans
        stats = await conn.scalar(sa.text("""
            SELECT last_analyze FROM pg_stat_user_tables WHERE relname = 'graph_search'
        """))
    assert stats is not None
    plans_work = [_plan_work(plan) for plan in plans]
    scans = [{"index": node.get("Index Name"), "kind": node["Node Type"],
              "order": (node.get("Order By") or "").split(" <=> ")[0]}
             for plan in plans for node in _nodes(plan)
             if node.get("Relation Name") == "graph_search"]
    assert all(scan["kind"] != "Seq Scan" for scan in scans), scans
    return {"rows": sum(work[0] for work in plans_work), "scans": scans,
            "buffers": sum(work[1] for work in plans_work), "returned": len(candidates.ids),
            "approximate": approximate}


async def _run_cutover(url, cfg, monkeypatch, history_before, caplog, *, loaded):
    stop, first = asyncio.Event(), asyncio.Event()
    stats = WriterStats()
    first_log = len(caplog.records)
    async with asyncio.TaskGroup() as group:
        if loaded:
            group.create_task(_writer(url, stop, first, stats))
            sampler = group.create_task(_sample(url, stop, stats))
            await asyncio.wait_for(first.wait(), timeout=10)
        try:
            started = monotonic()
            expand, backfill, indexes, analyze, updated = await asyncio.to_thread(
                prepare_graph_query_schema, url, reader_indexes=True,
            )
            assert updated >= REGISTRY_ROWS
            if loaded:
                stats.record(WriterTransaction("handoff", await _insert_after_preparation(url)))
            ready, unknown = await asyncio.to_thread(
                lambda: asyncio.run(_post_prepare_ready(url, cfg, monkeypatch)),
            )
            total = monotonic() - started
        finally:
            stop.set()
    worst, samples = sampler.result() if loaded else (0.0, 0)
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            history_after = await _history_counts(conn)
        vector_seed = await _prepared_vector_plan(engine)
    finally:
        await engine.dispose()
    delta = {name: history_after.get(name, 0) - history_before.get(name, 0)
             for name in history_before.keys() | history_after.keys()}
    delta = {name: count for name, count in delta.items() if count}
    writes = stats.writes
    overlaps = {
        "registry": 5 * writes, "messages": writes, "source_health": writes,
        "claim": 2 * writes, "edge": writes, "forget_request": writes,
    }
    preparation_delta = {name: delta.get(name, 0) - overlaps.get(name, 0)
                         for name in delta.keys() | overlaps.keys()}
    batches: dict[str, list[int]] = {}
    for record in caplog.records[first_log:]:
        if step := getattr(record, "online_batch_step", None):
            batches.setdefault(step, []).append(record.online_batch_size)
    return Cutover(expand, backfill, indexes, analyze, ready, total, worst,
                   stats.worst.seconds, writes, samples, unknown, delta,
                   {name: count for name, count in preparation_delta.items() if count}, {
                       "source": stats.worst.source, "steps": stats.worst.steps,
                       "waits": sorted(stats.worst.waits), "indexes": sorted(stats.worst.indexes),
                   }, vector_seed, dict(Counter(
                       step for record in caplog.records[first_log:]
                       if (step := getattr(record, "online_ddl_step", None)) is not None
                   )), batches, {step: len(sizes) - 1 for step, sizes in batches.items()})


async def _seed_cutover_template(url):
    await _revision(url, _BASE)
    engine = create_sql_engine(url)
    try:
        async with engine.begin() as conn:
            await populate_cutover_fixture(conn)
    finally:
        await engine.dispose()


async def test_graph_query_cutover_budget(pg_url, record_property, cfg, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=migrations_runner.__name__)
    cached = None
    if persistent_fixture_url() is not None:
        cached = await retained_template("cutover-0184") or await populated_template(
            "cutover-0184", _BASE, _seed_cutover_template,
        )
        source = make_url(cached.cache_url).set(database=cached.name)
        template_url = source.render_as_string(hide_password=False)
        load_seconds = cached.load_seconds
    else:
        template_url = pg_url
        started = monotonic()
        await _seed_cutover_template(template_url)
        load_seconds = monotonic() - started
    engine = create_sql_engine(template_url)
    try:
        async with engine.begin() as conn:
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

    template = make_url(template_url).database
    runs = []
    for loaded in (False, True, True, True):
        name = f"cutover_{uuid4().hex}"
        async with sandbox_database(template_url, template=template, name=name,
                                    disconnect_template=False) as url:
            run = await _run_cutover(
                url, cfg, monkeypatch, history_before, caplog, loaded=loaded,
            )
        record_property(f"graph_query_cutover_run_{len(runs)}", json.dumps(asdict(run)))
        runs.append(run)
    _, *loaded_runs = runs
    phases = (
        "expansion", "backfill", "indexes", "analyze", "post_prepare_ready", "from_0184_to_ready",
    )
    measurements = {
        phase: [min(values), median(values), max(values)]
        for phase in phases if (values := [getattr(run, phase) for run in loaded_runs])
    }
    receipt = {
        "postgres": [list(row) for row in settings], "runs": [asdict(run) for run in runs],
        "loaded_min_median_max": measurements,
        "machine": platform.machine(), "cpu_count": os.cpu_count(),
        "fixture_database_bytes": database_bytes, "fixture_load_seconds": load_seconds,
        "fixture_template": cached.receipt() if cached else None,
    }
    record_property("graph_query_cutover", json.dumps(receipt))
    print(json.dumps(receipt))  # retained by the named timing gate
    assert all(run.writes > 0 and run.index_progress_samples > 0 for run in loaded_runs)
    assert max(run.post_prepare_ready for run in loaded_runs) <= 300
    assert max(run.from_0184_to_ready for run in loaded_runs) <= 300
    assert max(run.max_writer_wait for run in loaded_runs) <= 1
    slowest = max(loaded_runs, key=lambda run: run.max_writer_transaction)
    assert slowest.max_writer_transaction <= 1, slowest.worst_writer
    assert all(not run.preparation_history_delta for run in runs)
    assert all(run.replay_unavailable == {"message_reaction": 20, "message_delete": 20}
               for run in loaded_runs)


async def _write_claim_while_preparing(conn, sequence, timings):
    graph_id = f"cutover-claim-writer:{sequence}"
    started = monotonic()
    await conn.execute(sa.text("""
        INSERT INTO registry (id, unit, kind, table_name)
        VALUES (:id, 'cutover-1', 'claim', 'claim')
    """), {"id": graph_id})
    await conn.execute(sa.text("""
        INSERT INTO claim (id, unit, kind, basis, state, writer, reasoning, confidence, part,
                           exposure, content)
        VALUES (:id, 'cutover-1', 'claim', 'inferred', 'hidden', 'cutover-writer', 'told',
                'low', 'fact', 'internal', '{"text":"generated cutover writer"}')
    """), {"id": graph_id})
    timings["claim"] = monotonic() - started


async def _waiting_claim_trigger(engine, holder_pid):
    async with engine.connect() as conn, asyncio.timeout(5):
        while True:
            async with conn.begin():
                blocked = (await conn.execute(sa.text("""
                    SELECT a.pid, l.mode, pg_blocking_pids(a.pid) AS blockers
                    FROM pg_stat_activity a JOIN pg_locks l USING (pid)
                    WHERE a.datname = current_database() AND a.pid <> pg_backend_pid()
                      AND a.query LIKE '%CREATE TRIGGER graph_claim_revocation_inherit%'
                      AND l.relation = 'claim'::regclass AND NOT l.granted
                """))).mappings().first()
            if blocked and holder_pid in blocked["blockers"]:
                return dict(blocked)
            await asyncio.sleep(0.01)


async def _claim_write_seconds(engine, sequence):
    async with engine.connect() as conn:
        started = monotonic()
        async with conn.begin():
            await _write_claim_while_preparing(conn, sequence, {})
        return monotonic() - started


async def test_online_preparation_retries_claim_trigger_after_write_lock(
    pg_url, caplog, record_property,
):
    await _revision(pg_url, "0192_replay_ready")
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as holder:
            pid = await holder.scalar(sa.text("SELECT pg_backend_pid()"))
            await _write_claim_while_preparing(holder, 1, {})
            acquired = monotonic()
            prepared = asyncio.create_task(asyncio.to_thread(
                prepare_graph_query_schema, pg_url, reader_indexes=True,
            ))
            blocked = await _waiting_claim_trigger(engine, pid)
            assert blocked["mode"] == "ShareRowExclusiveLock"
            writer = asyncio.create_task(_claim_write_seconds(engine, 2))
            await asyncio.sleep(max(0, 2 - (monotonic() - acquired)))
        held_seconds = monotonic() - acquired
        writer_seconds = await writer
        record_property("claim_ddl_lock", json.dumps({
            "holder_pid": pid, "held_seconds": held_seconds,
            "blocked": blocked, "concurrent_writer_seconds": writer_seconds,
        }))
        await prepared
        assert writer_seconds < 1, writer_seconds
        retries = [r.message for r in caplog.records
                   if getattr(r, "online_ddl_step", None) == "upgrade to 0193_claim_revocations"]
        assert retries and "attempt 1/" in retries[0], retries
        record_property("claim_ddl_retries", json.dumps(retries))
        await asyncio.to_thread(migrations_runner.run_migrations, pg_url)
        assert await asyncio.to_thread(migrations_runner.current_revision, pg_url) == (
            migrations_runner.head_revision()
        )
    finally:
        await engine.dispose()


async def test_online_preparation_lock_retry_exhaustion_is_resumable(pg_url, caplog, monkeypatch):
    await _revision(pg_url, "0192_replay_ready")
    monkeypatch.setattr(migrations_runner, "_ONLINE_DDL_ATTEMPTS", 2, raising=False)
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as holder:
            await _write_claim_while_preparing(holder, 1, {})
            with pytest.raises(RuntimeError, match=r"0193_claim_revocations.*2 attempts"):
                await asyncio.to_thread(prepare_graph_query_schema, pg_url, reader_indexes=True)
            # Below the 0212 merge the graph and registry arms are two tips.
            assert set(await asyncio.to_thread(migrations_runner.current_heads, pg_url)) == {
                "0192_replay_ready", "0164_resource_registry",
            }
            assert await holder.scalar(sa.text(
                "SELECT to_regclass('graph_claim_revocation') IS NULL"
            ))
        retries = [r for r in caplog.records
                   if getattr(r, "online_ddl_step", None) == "upgrade to 0193_claim_revocations"]
        assert len(retries) == 1 and "attempt 1/2" in retries[0].message
        await asyncio.to_thread(prepare_graph_query_schema, pg_url, reader_indexes=True)
        await asyncio.to_thread(migrations_runner.run_migrations, pg_url)
        assert await asyncio.to_thread(migrations_runner.current_revision, pg_url) == (
            migrations_runner.head_revision()
        )
    finally:
        await engine.dispose()


async def _measure_revocation_cutover(url, cfg, monkeypatch):
    stop, first = asyncio.Event(), asyncio.Event()
    stats = WriterStats()
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(_writer(url, stop, first, stats, write=_write_claim_while_preparing))
        sampler = tasks.create_task(_sample(url, stop, stats))
        await asyncio.wait_for(first.wait(), timeout=10)
        try:
            started = monotonic()
            await asyncio.to_thread(prepare_claim_revocations, url)
            preparation = monotonic() - started
            await asyncio.to_thread(prepare_graph_query_schema, url, reader_indexes=True)
            ready, _ = await asyncio.to_thread(
                lambda: asyncio.run(_post_prepare_ready(url, cfg, monkeypatch)),
            )
        finally:
            stop.set()
    wait, _ = sampler.result()
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            assert await conn.scalar(sa.text("""
                SELECT count(*) FROM graph_claim_revocation
                 WHERE unit = 'cutover-1' AND graph_id LIKE 'cutover-claim-writer:%'
            """)) == stats.writes
    finally:
        await engine.dispose()
    return {
        "preparation_seconds": preparation, "start_to_ready_seconds": ready,
        "max_write_lock_seconds": wait, "max_write_transaction_seconds": stats.worst.seconds,
        "writes": stats.writes,
    }


async def test_claim_revocation_cutover_budget(pg_url, record_property, cfg, monkeypatch):
    await _revision(pg_url, _BASE)
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            await populate_cutover_fixture(conn)
            assert await conn.scalar(sa.text("SELECT count(*) FROM registry")) == REGISTRY_ROWS
        await asyncio.to_thread(prepare_graph_query_schema, pg_url)
        await asyncio.to_thread(command.upgrade, alembic_config(pg_url), "0192_replay_ready")
        async with engine.begin() as conn:
            await conn.execute(sa.text("""
                WITH cohort AS (SELECT id FROM claim WHERE unit = 'cutover-1' ORDER BY id LIMIT 48),
                chain AS (SELECT id, lag(id) OVER (ORDER BY id) AS predecessor FROM cohort)
                UPDATE claim SET replaces = chain.predecessor,
                    state = CASE WHEN claim.id = (SELECT max(id) FROM cohort)
                                 THEN 'hidden' ELSE 'superseded' END
                  FROM chain WHERE claim.unit = 'cutover-1' AND claim.id = chain.id
            """))
    finally:
        await engine.dispose()
    runs = []
    for _ in range(3):
        async with sandbox_database(pg_url, template=make_url(pg_url).database) as url:
            runs.append(await _measure_revocation_cutover(url, cfg, monkeypatch))
    receipt = json.dumps({"fixture_registry_rows": REGISTRY_ROWS, "runs": runs})
    record_property("claim_revocation_cutover", receipt)
    print(receipt)
    assert all(run["writes"] > 0 for run in runs)
    assert max(run["start_to_ready_seconds"] for run in runs) <= 300
    assert max(run["max_write_lock_seconds"] for run in runs) <= 1
    assert max(run["max_write_transaction_seconds"] for run in runs) <= 1
