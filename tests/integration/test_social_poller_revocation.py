"""The real poller preserves typed login state in a restore."""

import pytest
import sqlalchemy as sa

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.subject import sandbox_as_of
from tests.integration.test_social_poller import World


@pytest.mark.parametrize("outcome", ["locked", "backed_off"])
async def test_restored_poller_keeps_a_login_brake_denied_to_every_unit(
    clean_pg_url, pg_template, outcome,
):
    engine = create_sql_engine(clean_pg_url)
    world = World(store=SqlSocialStreamStore(engine), engine=engine)
    now_ms = int(world.clock().timestamp() * 1000)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH).values(
                source="social.instagram", scope="", event="transition", outcome=outcome,
                at_ms=now_ms, detail="Synthetic private provider note 923s", units=[],
                revoked=True,
            ))
        async with engine.connect() as conn:
            cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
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
