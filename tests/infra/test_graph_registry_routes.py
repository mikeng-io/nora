"""Registry routing and old-row backfill against Postgres."""

import pytest
import sqlalchemy as sa

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.registry_routes import RegistryRoutesUnavailableError, backfill_routes
from nora.infra.sql.schema import METADATA
from tests.integration.snapshot_rows import ROWS


async def test_registry_routes_every_registered_family(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            # These rows model the data that was present before compatibility routing.
            await conn.execute(sa.text("ALTER TABLE registry DISABLE TRIGGER "
                                       "graph_route_compatible_insert"))
            entity = ROWS["entity"](0)
            await conn.execute(sa.text(
                "INSERT INTO registry (id, unit, kind) VALUES "
                "(:entity, 'u', 'entity'), ('item:generated', 'u', 'item'), "
                "('aggregate:generated', 'u', 'aggregate')"
            ), {"entity": entity["id"]})
            for table, row in (
                ("entity", entity),
                ("messages", {**ROWS["messages"](0), "unit": "u", "graph_id": "item:generated"}),
                ("rollup_build", ROWS["rollup_build"](0)),
                ("rollup_tie", {
                    **ROWS["rollup_tie"](0), "unit": "u", "graph_id": "aggregate:generated",
                }),
            ):
                await conn.execute(sa.insert(METADATA.tables[table]).values(row))
            before = (await conn.scalars(sa.text(
                "SELECT image::text FROM row_history WHERE table_name = 'registry' ORDER BY id"
            ))).all()
            await conn.execute(sa.text("ALTER TABLE registry ENABLE TRIGGER "
                                       "graph_route_compatible_insert"))
        assert await backfill_routes(engine) == 3
        assert await backfill_routes(engine) == 0
        async with engine.begin() as conn:
            routes = dict((await conn.execute(sa.text(
                "SELECT id, table_name FROM registry WHERE unit = 'u'"
            ))).all())
            assert routes == {
                entity["id"]: "entity", "item:generated": "messages",
                "aggregate:generated": "rollup_tie",
            }
            assert (await conn.scalars(sa.text(
                "SELECT image::text FROM row_history WHERE table_name = 'registry' ORDER BY id"
            ))).all() == before
            await conn.execute(sa.text(
                "UPDATE registry SET content_hash = 'generated' WHERE id = :entity AND unit = 'u'"
            ), {"entity": entity["id"]})
            assert await conn.scalar(sa.text(
                "SELECT count(*) FROM row_history WHERE table_name = 'registry'"
            )) == len(before) + 1
    finally:
        await engine.dispose()


async def test_backfill_refuses_a_registry_without_source_provenance(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "INSERT INTO registry (id, unit, kind) VALUES ('missing', 'u', 'item')"
            ))
        with pytest.raises(RegistryRoutesUnavailableError, match="1 missing, 0 ambiguous"):
            await backfill_routes(engine)
        async with engine.connect() as conn:
            assert await conn.scalar(sa.text(
                "SELECT count(*) FROM registry WHERE id = 'missing' AND table_name IS NULL"
            )) == 1
    finally:
        await engine.dispose()


async def test_backfill_routes_a_tombstone_from_its_pruned_source_history(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("""
                INSERT INTO registry (id, unit, kind, state, content_hash, tombstoned_at)
                VALUES ('pruned', 'u', 'item', 'tombstoned', 'generated-digest', now())
            """))
            await conn.execute(sa.text("""
                INSERT INTO source_health (source, scope, event, outcome, at_ms, graph_id, unit)
                VALUES ('presence', 'generated', 'poll', 'ok', 1, 'pruned', 'u')
            """))
            await conn.execute(sa.text("DELETE FROM source_health WHERE graph_id = 'pruned'"))
        assert await backfill_routes(engine) == 1
        async with engine.connect() as conn:
            assert await conn.scalar(sa.text(
                "SELECT table_name FROM registry WHERE id = 'pruned'"
            )) == "source_health"
    finally:
        await engine.dispose()


async def test_backfill_refuses_ambiguous_source_provenance(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "INSERT INTO registry (id, unit, kind) VALUES ('ambiguous', 'u', 'item')"
            ))
            message = ROWS["messages"](0)
            await conn.execute(sa.insert(METADATA.tables["messages"]).values(
                {**message, "unit": "u", "graph_id": "ambiguous"},
            ))
            await conn.execute(sa.insert(METADATA.tables["message_edit"]).values(
                message_id=message["id"], ts=message["ts"], body="Generated edit",
                unit="u", graph_id="ambiguous",
            ))
        with pytest.raises(RegistryRoutesUnavailableError, match="0 missing, 1 ambiguous"):
            await backfill_routes(engine)
    finally:
        await engine.dispose()
