"""Production's rollups reach 0224 unregistered; registration gives them location exposure."""

import asyncio

import pytest
import sqlalchemy as sa
from alembic import command

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import alembic_config
from nora.infra.sql.schema import ROLLUP_COLOCATION, ROLLUP_OUTING
from nora.memory.adapters.stored_row_registration import SqlStoredRows
from nora.memory.app.register_stored_rows import RegisterStoredRows
from tests.infra.test_aggregate_registration import _rollup_registration
from tests.infra.test_register_stored_rows import _legacy_fixture, _snapshots

pytestmark = pytest.mark.fresh_database

_ROLLUPS = (ROLLUP_COLOCATION, ROLLUP_OUTING)


async def _as_before_0224(engine) -> None:
    """v7 wrote these rollups with a unit, no graph_id and internal exposure."""
    async with engine.begin() as conn:
        for table in _ROLLUPS:
            check = f"ck_{table.name}_graph_pair"
            await conn.execute(sa.schema.DDL(f"ALTER TABLE {table.name} DROP CONSTRAINT {check}"))
            await conn.execute(sa.update(table).values(exposure="internal"))
            await conn.execute(sa.schema.DDL(
                f"ALTER TABLE {table.name} ADD CONSTRAINT {check} "
                "CHECK ((unit IS NULL) = (graph_id IS NULL)) NOT VALID",
            ))


async def test_0224_passes_unregistered_rollups_and_registration_sets_location(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        expected = await _legacy_fixture(engine)
        assert all(row["exposure"] == "location"
                   for table in _ROLLUPS for row in expected[table.name].values())
        await _as_before_0224(engine)
        cfg = alembic_config(clean_pg_url)
        await asyncio.to_thread(command.downgrade, cfg, "0223_wake_claim_identities")
        await asyncio.to_thread(command.upgrade, cfg, "head")
        async with engine.connect() as conn:
            for table in _ROLLUPS:
                rows = (await conn.execute(sa.select(
                    table.c.unit.is_not(None), table.c.graph_id.is_(None), table.c.exposure,
                ))).all()
                assert rows and set(rows) == {(True, True, "internal")}, table.name
        await RegisterStoredRows(SqlStoredRows(engine, _rollup_registration().scope)).run()
        async with engine.connect() as conn:
            registered = await _snapshots(conn)
        for table in _ROLLUPS:
            assert registered[table.name] == expected[table.name], table.name
    finally:
        await engine.dispose()
