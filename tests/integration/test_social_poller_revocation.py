"""The real poller preserves typed login state in a revoked restore."""

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.subject import sandbox_as_of
from tests.infra.test_item_registration import _registration
from tests.integration.test_social_poller import World


@pytest.mark.parametrize("outcome", ["locked", "backed_off"])
async def test_restored_poller_keeps_a_forgotten_login_brake(clean_pg_url, pg_template, outcome):
    engine = create_sql_engine(clean_pg_url)
    world = World(store=SqlSocialStreamStore(engine), engine=engine)
    now_ms = int(world.clock().timestamp() * 1000)
    graph_id = "generated-login-brake"
    unit = "generated-poller-unit"
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.insert(REGISTRY).values(
                unit=unit, id=graph_id, kind="item", table_name=SOURCE_HEALTH.name,
            ))
            await conn.execute(sa.insert(SOURCE_HEALTH).values(
                source="social.instagram", scope="", event="transition", outcome=outcome,
                at_ms=now_ms, detail="Synthetic private provider note 923s", unit=unit,
                graph_id=graph_id, state="live",
            ))
        async with engine.connect() as conn:
            cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
        await SqlMemoryIntake(engine, _registration(), SqlCognitiveGraph(engine)).forget(
            unit=unit, author="generated", targets=(graph_id,), at=cut,
        )
        async with sandbox_as_of(
            clean_pg_url, cut, template=pg_template, revocation_authority_url=clean_pg_url,
        ) as (url, _):
            target = create_sql_engine(url)
            try:
                restored = World(
                    store=SqlSocialStreamStore(target), engine=target, clock=world.clock,
                )
                health = SqlSourceHealthLog(target)
                rows = await health.transitions(source="social.instagram", since_ms=now_ms)
                assert rows and "private provider note" not in repr(rows)
                world.clock.at(seconds=922)
                await restored.poller(health=health).tick()
                assert not restored.probes()
                if outcome == "locked":
                    assert await health.record(
                        source="social.instagram", scope="", event="transition", outcome="cleared",
                        at_ms=int(world.clock().timestamp() * 1000),
                    )
                world.clock.at(seconds=924)
                await restored.poller(health=health).tick()
                assert restored.probes()
            finally:
                await target.dispose()
    finally:
        await engine.dispose()
