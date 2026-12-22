"""The handles an item tags and mentions reach the Record through the poller."""

import dataclasses

import sqlalchemy as sa

from nora.domain.social_stream import Page
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.infra.sql.social_stream import SqlSocialStreamStore
from tests.integration.test_social_poller import (
    ADA,
    BEA,
    World,
    frame,
    held,
    post,
    probe,
    quiet,
    story,
)


async def test_tagged_and_mentioned_handles_are_recorded_with_new_items(clean_pg_url) -> None:
    engine = create_sql_engine(clean_pg_url)
    world = World(store=SqlSocialStreamStore(engine), engine=engine)
    try:
        quiet(world, BEA)
        world.source.probes[ADA] = probe(marker=100, posts=2)
        tagged = dataclasses.replace(post(world, "p1"), tagged=("synth_a", "synth_b"))
        world.source.pages[ADA] = Page(items=(tagged, post(world, "p2")), next_cursor=None)
        world.source.stories[ADA] = story(dataclasses.replace(
            frame("f1", world.clock), tagged=("synth_c",), mentioned=("synth_d",),
        ))
        held(world, "f1")
        await world.poller().tick()
        i = SOCIAL_ITEM.c
        async with engine.connect() as conn:
            rows = (await conn.execute(sa.select(i.item_id, i.tagged, i.mentioned))).all()
        assert {r.item_id: (r.tagged, r.mentioned) for r in rows} == {
            "p1": (["synth_a", "synth_b"], []), "p2": ([], []), "f1": (["synth_c"], ["synth_d"]),
        }
    finally:
        await engine.dispose()
