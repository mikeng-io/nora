"""A bridge lease is judged by its own database, not by the server that database is on."""

import psycopg
import sqlalchemy as sa

from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import BRIDGE_WORK


async def test_a_speaking_lock_in_another_database_keeps_no_lease(clean_pg_url, pg_admin):
    """One server can hold two Noras; the other's live session says nothing about this row."""
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.insert(BRIDGE_WORK).values(
                kind="turn", ordinal=0, platform="signal", account_key="generated-account",
                conversation_id="generated-room", state="running", generation=1,
                lease_owner="generated", payload={},
                leased_until=sa.func.now() - sa.text("interval '1 minute'")))
        with psycopg.connect(pg_admin.dsn(pg_admin.maintenance_db), autocommit=True) as other:
            other.execute("SELECT pg_advisory_lock(hashtext(%s), hashtext(%s))",
                          ("nora-bridge-speak", "signal:generated-room"))
            assert await SqlBridgeStore(engine).expire_leases() == 1
        async with engine.connect() as conn:
            assert await conn.scalar(sa.select(BRIDGE_WORK.c.state)) == "pending"
    finally:
        await engine.dispose()
