"""Verify graph query migration ordering and retries."""

import asyncio
from time import monotonic

import pytest
import sqlalchemy as sa
from alembic import command

from nora.infra.sql import migrations_runner
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_revocations import read_revocations_in
from nora.infra.sql.migrations_runner import (
    alembic_config,
    current_revision,
    head_revision,
    prepare_claim_revocations,
    prepare_graph_query_schema,
    run_migrations,
)
from tests.fixtures.graph_query_shapes import HEALTH_ROWS, MESSAGE_ROWS
from tests.infra.test_graph_query_cutover import _compatible_insert
from tests.infra.test_retrieval_scope import UNIT, claim_values

_BASE = "0184_presence_fix_unit"


async def test_lexical_room_activation_requires_the_prepared_index(pg_url):
    await asyncio.to_thread(command.downgrade, alembic_config(pg_url), "0203_search_lexical_room")
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("DROP INDEX idx_graph_search_lexical_room")
        with pytest.raises(RuntimeError, match="the lexical room range index is not ready"):
            await asyncio.to_thread(run_migrations, pg_url)
        await asyncio.to_thread(
            command.downgrade, alembic_config(pg_url), "0202_search_short_vector_ready",
        )
        await asyncio.to_thread(prepare_graph_query_schema, pg_url, reader_indexes=True)
        assert await asyncio.to_thread(current_revision, pg_url) == "0205_search_room_key"
        await asyncio.to_thread(run_migrations, pg_url)
        assert await asyncio.to_thread(current_revision, pg_url) == head_revision()
    finally:
        await engine.dispose()


async def test_claim_revocation_cutover_fills_the_index_without_rewriting_history(pg_url):
    await asyncio.to_thread(command.downgrade, alembic_config(pg_url), "0192_replay_ready")
    engine = create_sql_engine(pg_url)
    try:
        graph = SqlCognitiveGraph(engine)
        await graph.create(CLAIM, claim_values("cutover-before"))
        await graph.revise(CLAIM, claim_values("cutover-after", replaces="cutover-before"))
        history = sa.text("""
            SELECT image::text, recorded_at, superseded_at
              FROM row_history WHERE table_name = 'claim' ORDER BY id
        """)
        async with engine.begin() as conn:
            await conn.execute(sa.update(CLAIM).where(
                CLAIM.c.id == "cutover-after", CLAIM.c.unit == UNIT,
            ).values(state="hidden"))
            before = (await conn.execute(history)).all()
            old_overlay = await read_revocations_in(conn)
        await asyncio.to_thread(
            command.upgrade, alembic_config(pg_url), "0193_claim_revocations",
        )
        with pytest.raises(RuntimeError, match="claim revocation preparation is incomplete"):
            await asyncio.to_thread(run_migrations, pg_url)
        await asyncio.to_thread(prepare_claim_revocations, pg_url)
        await asyncio.to_thread(prepare_claim_revocations, pg_url)
        await asyncio.to_thread(run_migrations, pg_url)
        async with engine.connect() as conn:
            assert (await conn.execute(history)).all() == before
            assert (await read_revocations_in(conn)).keys == old_overlay.keys
            assert await conn.scalar(sa.select(
                sa.func.nora_graph_revoked(UNIT, "cutover-before"),
            )) is True
    finally:
        await engine.dispose()


async def test_graph_query_cutover_order(pg_url, monkeypatch):
    await asyncio.to_thread(command.downgrade, alembic_config(pg_url), _BASE)
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("LOCK TABLE registry IN ROW SHARE MODE"))
            started = monotonic()
            with monkeypatch.context() as retry_budget:
                retry_budget.setattr(migrations_runner, "_ONLINE_DDL_ATTEMPTS", 2)
                with pytest.raises(RuntimeError, match=r"0185_registry_route.*2 attempts"):
                    await asyncio.to_thread(prepare_graph_query_schema, pg_url)
            assert monotonic() - started < 5
        assert await asyncio.to_thread(current_revision, pg_url) == _BASE
        await _cancel_concurrent_index(engine, pg_url)
        async with engine.begin() as conn:
            await conn.execute(sa.text("""
                INSERT INTO graph_replay_receipt (unit, pass_id, clock, inputs)
                VALUES ('cutover-1', 'original', now(), '{"prior":"messages"}')
            """))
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
            await conn.execute(sa.text("""
                INSERT INTO graph_replay_receipt (unit, pass_id, clock, inputs)
                VALUES ('cutover-1', 'late', now(), '{"new":"messages"}')
            """))
        await asyncio.to_thread(command.upgrade, alembic_config(pg_url), "0192_replay_ready")
        async with engine.connect() as conn:
            assert await conn.scalar(sa.text(
                "SELECT table_name FROM registry WHERE id = 'late' AND unit = 'cutover-1'"
            )) == "entity"
            memberships = await conn.scalars(sa.text("""
                SELECT graph_id FROM graph_replay_receipt_input
                 WHERE unit = 'cutover-1' ORDER BY graph_id
            """))
            assert memberships.all() == ["new", "prior"]
        await asyncio.to_thread(prepare_graph_query_schema, pg_url, reader_indexes=True)
        await asyncio.to_thread(run_migrations, pg_url)
    finally:
        await engine.dispose()


async def test_search_forget_eviction_activates_only_at_cutover(pg_url):
    await asyncio.to_thread(command.downgrade, alembic_config(pg_url), _BASE)
    engine = create_sql_engine(pg_url)
    installed = sa.text("""
        SELECT EXISTS (SELECT FROM pg_trigger WHERE tgrelid = 'forget_request'::regclass
                        AND tgname = 'graph_search_evict_forgotten')
    """)
    indexed = sa.text("""
        SELECT graph_id, embedding IS NOT NULL AS embedded FROM graph_search ORDER BY graph_id
    """)
    try:
        async with engine.begin() as conn:
            await _compatible_insert(conn, 0)
            await _compatible_insert(conn, 1)
        await asyncio.to_thread(prepare_graph_query_schema, pg_url)
        async with engine.begin() as conn:
            assert await conn.scalar(installed) is False
            await conn.execute(sa.text("""
                UPDATE graph_search
                   SET embedding = array_fill(1::real, ARRAY[2048])::halfvec(2048),
                       embedding_model = 'fixture'
            """))
            [forgotten, retained] = (await conn.execute(sa.text("""
                SELECT graph_id, unit FROM graph_search ORDER BY graph_id
            """))).all()
            await conn.execute(sa.text("""
                INSERT INTO registry (id, unit, kind) VALUES ('handoff-forget', :unit, 'item')
            """), {"unit": forgotten.unit})
            await conn.execute(sa.text("""
                INSERT INTO forget_request (author, targets, delete_now, graph_id, unit)
                VALUES ('fixture', ARRAY[:target], false, 'handoff-forget', :unit)
            """), {"target": forgotten.graph_id, "unit": forgotten.unit})
            assert (await conn.execute(indexed)).all() == [
                (forgotten.graph_id, True), (retained.graph_id, True),
            ]
        await asyncio.to_thread(command.upgrade, alembic_config(pg_url), "0192_replay_ready")
        async with engine.connect() as conn:
            assert await conn.scalar(installed) is True
            assert (await conn.execute(indexed)).all() == [(retained.graph_id, True)]
    finally:
        await engine.dispose()


async def test_online_preparation_retries_a_contended_index(pg_url):
    await asyncio.to_thread(command.downgrade, alembic_config(pg_url), _BASE)
    await asyncio.to_thread(command.upgrade, alembic_config(pg_url), "0188_graph_search_scope")
    engine = create_sql_engine(pg_url)
    try:
        async with asyncio.TaskGroup() as tasks, engine.begin() as holder:
            await holder.execute(sa.text("LOCK TABLE registry IN SHARE UPDATE EXCLUSIVE MODE"))
            tasks.create_task(asyncio.to_thread(prepare_graph_query_schema, pg_url))
            async with asyncio.timeout(5), engine.connect() as observer:
                while True:
                    async with observer.begin():
                        index_waiting = await observer.scalar(sa.text("""
                                SELECT EXISTS (SELECT FROM pg_stat_activity
                                 WHERE query LIKE 'CREATE INDEX CONCURRENTLY idx_q_registry_ready%'
                                   AND wait_event_type = 'Lock')
                            """))
                    if index_waiting:
                        break
                    await asyncio.sleep(0.02)
            # A single DDL attempt permits at most 750ms of lock waiting.
            await asyncio.sleep(0.9)
        await asyncio.to_thread(run_migrations, pg_url)
        assert await asyncio.to_thread(current_revision, pg_url) == head_revision()
    finally:
        await engine.dispose()


async def test_online_preparation_builds_indexes_with_serial_maintenance(pg_url):
    await asyncio.to_thread(command.downgrade, alembic_config(pg_url), _BASE)
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            default_workers = await conn.scalar(sa.text("SHOW max_parallel_maintenance_workers"))
            await conn.exec_driver_sql("""
                CREATE TABLE fixture_index_maintenance (name text, workers integer)
            """)
            await conn.exec_driver_sql("""
                CREATE FUNCTION fixture_record_index_maintenance() RETURNS event_trigger
                LANGUAGE plpgsql AS $$
                BEGIN
                    INSERT INTO fixture_index_maintenance
                    SELECT object_identity, current_setting('max_parallel_maintenance_workers')::int
                    FROM pg_event_trigger_ddl_commands() WHERE command_tag = 'CREATE INDEX';
                END
                $$
            """)
            await conn.exec_driver_sql("""
                CREATE EVENT TRIGGER fixture_online_index_maintenance ON ddl_command_end
                EXECUTE FUNCTION fixture_record_index_maintenance()
            """)
        await asyncio.to_thread(prepare_graph_query_schema, pg_url, reader_indexes=True)
        async with engine.begin() as conn:
            actual = dict((await conn.execute(sa.text(
                "SELECT name, workers FROM fixture_index_maintenance"
            ))).all())
            assert {f"public.{name}" for name in (
                "idx_q_registry_ready", "idx_graph_search_scope",
                "idx_graph_replay_receipt_input_parent", "idx_graph_replay_ready_input_order",
                "idx_q_due_guess_window", "idx_graph_aggregate_revocation_build",
                "idx_graph_search_vector_room_time", "idx_graph_search_lexical_room_time",
            )} <= actual.keys(), actual
            assert set(actual.values()) == {0}, actual
            assert await conn.scalar(sa.text("SHOW max_parallel_maintenance_workers")) == (
                default_workers
            )
            await conn.exec_driver_sql("SET LOCAL max_parallel_maintenance_workers = 2")
            await conn.exec_driver_sql(
                "CREATE INDEX fixture_observer_index ON fixture_index_maintenance (workers)",
            )
            assert await conn.scalar(sa.text("""
                SELECT workers FROM fixture_index_maintenance
                WHERE name = 'public.fixture_observer_index'
            """)) == 2
    finally:
        await engine.dispose()


async def test_online_preparation_analyzes_graph_reads_before_activation(pg_url):
    await asyncio.to_thread(command.downgrade, alembic_config(pg_url), _BASE)
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            await _compatible_insert(conn, 1)
        await asyncio.to_thread(prepare_graph_query_schema, pg_url, reader_indexes=True)
        assert await asyncio.to_thread(current_revision, pg_url) == "0205_search_room_key"
        tables = {"claim", "graph_search", "registry", "row_history", "source_health",
                  "graph_claim_revocation", "graph_aggregate_revocation",
                  "graph_replay_ready_input", "graph_replay_receipt_input"}
        async with engine.connect() as conn:
            analyzed = await conn.scalars(sa.text("""
                SELECT relname FROM pg_stat_user_tables WHERE last_analyze IS NOT NULL
            """))
            assert tables <= set(analyzed)
            assert await conn.scalar(sa.text("""
                SELECT indisvalid AND indisready FROM pg_index
                WHERE indexrelid = 'idx_graph_search_vector_room_time'::regclass
            """))
        await asyncio.to_thread(run_migrations, pg_url)
        assert await asyncio.to_thread(current_revision, pg_url) == head_revision()
    finally:
        await engine.dispose()


async def test_short_vector_cutover_backfills_existing_embeddings(pg_url):
    await asyncio.to_thread(command.downgrade, alembic_config(pg_url), "0200_search_lineage_ready")
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            await _compatible_insert(conn, 1)
            await conn.execute(sa.text("""
                UPDATE graph_search SET embedding = array_fill(1::real, ARRAY[2048])::halfvec(2048),
                                        embedding_model = 'fixture'
            """))
        with pytest.raises(RuntimeError, match="search short-vector preparation is incomplete"):
            await asyncio.to_thread(run_migrations, pg_url)
        await asyncio.to_thread(prepare_graph_query_schema, pg_url, reader_indexes=True)
        await asyncio.to_thread(prepare_graph_query_schema, pg_url, reader_indexes=True)
        await asyncio.to_thread(run_migrations, pg_url)
        async with engine.connect() as conn:
            assert await conn.scalar(sa.text("""
                SELECT attstorage::text FROM pg_attribute
                 WHERE attrelid = 'graph_search'::regclass AND attname = 'embedding_prefix'
            """)) == "p"
            matches = await conn.scalars(sa.text("""
                SELECT embedding_prefix = subvector(embedding, 1, 256)::halfvec(256)
                  FROM graph_search WHERE embedding IS NOT NULL
            """))
            assert matches.all() == [True]
    finally:
        await engine.dispose()


async def test_cutover_writer_keys_span_the_fixture_keyspace(pg_url):
    await asyncio.to_thread(command.downgrade, alembic_config(pg_url), _BASE)
    engine = create_sql_engine(pg_url)
    try:
        async with engine.begin() as conn:
            for sequence in range(20):
                await _compatible_insert(conn, sequence)
            rows = (await conn.execute(sa.text("SELECT id, unit FROM registry"))).all()
        assert {row.unit for row in rows} == {"cutover-1", "cutover-2", "cutover-3"}
        for prefix, count in (("health:", HEALTH_ROWS), ("message:", MESSAGE_ROWS)):
            keys = [int(row.id.split(":")[1]) for row in rows if row.id.startswith(prefix)]
            assert len(set(keys)) == 20
            assert min(keys) <= count // 5
            assert max(keys) >= 4 * count // 5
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
