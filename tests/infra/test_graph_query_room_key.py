"""The stored search room follows the backing row across both upgrade paths."""

import asyncio

import pytest
import sqlalchemy as sa
from alembic import command

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.infra.sql import registry_routes
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations import search_room_key
from nora.infra.sql.migrations_runner import (
    alembic_config,
    prepare_graph_query_schema,
    run_migrations,
)
from nora.memory import GraphReadBudget, GraphReadTime
from nora.memory.adapters.query_engine_search import ROOM_KEY_READY
from nora.memory.wire import graph_query_engine
from tests.infra.test_graph_query_cutover import _compatible_insert
from tests.infra.test_retrieval_scope import AT, READ
from tests.infra.test_retrieval_scope import scenario as scenario


@pytest.mark.parametrize("revision", [
    "0184_presence_fix_unit", "0204_search_lexical_room_ready", "0206_search_room_key_ready",
    "0207_search_lexical_time",
])
async def test_search_room_key_converges_across_upgrade_paths(pg_url, revision, monkeypatch):
    await asyncio.to_thread(command.downgrade, alembic_config(pg_url), revision)
    db = create_sql_engine(pg_url)
    try:
        async with db.begin() as conn:
            await _compatible_insert(conn, 1)
            await _compatible_insert(conn, 2)
            await conn.exec_driver_sql("""
                UPDATE messages SET lineage = '[["message", null, "signal:prior"]]'::jsonb
                WHERE graph_id LIKE '%:concurrent:1'
            """)
            await conn.exec_driver_sql("""
                UPDATE graph_search SET embedding = array_fill(1::real, ARRAY[2048])::halfvec(2048),
                       embedding_model = 'fixture'
                WHERE graph_id LIKE '%:concurrent:1'
            """)
        before_planes = revision == "0184_presence_fix_unit"

        activated = revision.startswith(("0206", "0207"))

        async def check_preparation_is_unvalidated(engine):
            # The backfill never validates the key; a start past activation stays validated.
            async with engine.connect() as conn:
                assert await conn.scalar(ROOM_KEY_READY) == activated

        if before_planes:
            fill = registry_routes.backfill_search_planes

            async def fill_with_writer(engine):
                async with engine.begin() as conn:
                    await _compatible_insert(conn, 4)
                    assert await conn.scalar(sa.text("""
                        SELECT lineage_room FROM graph_search WHERE graph_id LIKE '%:concurrent:4'
                    """)) == ""
                changed = await fill(engine)
                await check_preparation_is_unvalidated(engine)
                return changed

            monkeypatch.setattr(registry_routes, "backfill_search_planes", fill_with_writer)
        else:
            forward_fill = search_room_key.backfill_room_key

            async def fill_with_embedding_writer(engine):
                async with engine.begin() as conn:
                    assert await conn.scalar(sa.text("""
                        UPDATE graph_search SET embed_attempts = embed_attempts + 1
                        WHERE graph_id LIKE '%:concurrent:1' RETURNING lineage_room
                    """)) == "signal:prior"
                await forward_fill(engine)
                await check_preparation_is_unvalidated(engine)

            monkeypatch.setattr(
                search_room_key, "backfill_room_key", fill_with_embedding_writer,
            )
        await asyncio.to_thread(prepare_graph_query_schema, pg_url, reader_indexes=True)
        async with db.connect() as conn:
            # Media preparation advances through the room-key validation revision.
            assert await conn.scalar(ROOM_KEY_READY)
            expected = [("", False)] * (2 if before_planes else 1) + [("signal:prior", True)]
            assert (await conn.execute(sa.text("""
                SELECT lineage_room, embedding IS NOT NULL FROM graph_search ORDER BY lineage_room
            """))).all() == expected
        await asyncio.to_thread(run_migrations, pg_url)
        async with db.begin() as conn:
            assert await conn.scalar(ROOM_KEY_READY)
            indexes = (await conn.execute(sa.text("""
                SELECT c.relname, i.indisvalid, pg_get_indexdef(c.oid)
                FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
                WHERE i.indrelid = 'graph_search'::regclass AND c.relname LIKE '%room%'
                ORDER BY c.relname
            """))).all()
            assert [row.relname for row in indexes] == [
                "idx_graph_search_lexical_room_time", "idx_graph_search_vector_room_time",
            ]
            assert all(row.indisvalid and "lineage_room" in row.pg_get_indexdef for row in indexes)
            lexical, vector = indexes
            assert "(unit, lineage_room, COALESCE(occurred_at, asserted_at) DESC, graph_id)" in (
                lexical.pg_get_indexdef
            )
            assert "INCLUDE (occurred_at, asserted_at)" in lexical.pg_get_indexdef
            assert "(unit, embedding_model, lineage_room, " in vector.pg_get_indexdef
            assert "COALESCE(occurred_at, asserted_at) DESC, graph_id)" in vector.pg_get_indexdef
            assert "INCLUDE (occurred_at, asserted_at)" in vector.pg_get_indexdef
            assert "WHERE (embedding IS NOT NULL)" in vector.pg_get_indexdef
            await _compatible_insert(conn, 3)
            assert await conn.scalar(sa.text("""
                SELECT lineage_room FROM graph_search WHERE graph_id LIKE '%:concurrent:3'
            """)) == ""
            await conn.exec_driver_sql("""
                UPDATE messages SET lineage = '[["message", null, "signal:new"]]'::jsonb
                WHERE graph_id LIKE '%:concurrent:3'
            """)
            assert await conn.scalar(sa.text("""
                SELECT lineage_room FROM graph_search WHERE graph_id LIKE '%:concurrent:3'
            """)) == "signal:new"
            assert await conn.scalar(sa.text("""
                SELECT bool_and(lineage_room IS NOT NULL
                                AND lineage_room = nora_graph_lineage_room(lineage))
                FROM graph_search
            """)) is True
    finally:
        await db.dispose()


@pytest.mark.fresh_database
async def test_unset_search_room_key_makes_both_seeds_unavailable(scenario):
    await scenario.claim("room-key-target", content={"text": "Synthetic room key evidence"})
    async with scenario.engine.begin() as conn:
        await conn.exec_driver_sql("""
            UPDATE graph_search SET embedding = array_fill(1::real, ARRAY[2048])::halfvec(2048),
                   embedding_model = 'fixture'
        """)
        await conn.exec_driver_sql(
            "ALTER TABLE graph_search DROP CONSTRAINT ck_graph_search_lineage_room",
        )
        await conn.exec_driver_sql(
            "ALTER TABLE graph_search DISABLE TRIGGER graph_search_room_key",
        )
        await conn.exec_driver_sql("UPDATE graph_search SET lineage_room = NULL")
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    store = graph_query_engine(scenario.engine, access, lineage)
    budget = GraphReadBudget(10, 10, 2, 10, 10, 10)
    async with store.open_audience(READ, frozenset(), GraphReadTime(AT), budget) as read:
        for result in (
            await read.lexical("Synthetic room key evidence"),
            await read.vector([1.0] * 2048, "fixture"),
        ):
            assert result.status == "unavailable" and not result.values
            assert result.cause == "search_room_key_unavailable"
