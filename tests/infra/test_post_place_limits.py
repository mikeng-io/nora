"""Where a post was taken: who may be shown it, directly or through a row that cites it."""
from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.schema import SOCIAL_ITEM_STATE
from nora.memory.domain.retrieval import ReadingRoom
from nora.persons import Life360Membership
from nora.policy import Policy
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
    UNIT,
    references,
)
from tests.infra.test_retrieval_scope import scenario as scenario


async def social_state(scenario, item_id: str, state: str, place: str | None = None) -> None:
    async with scenario.engine.begin() as conn:
        graph_id = (await conn.execute(sa.insert(REGISTRY).values(
            id=str(uuid4()), unit=UNIT, kind="item",
        ).returning(REGISTRY.c.id))).scalar_one()
        await conn.execute(sa.insert(SOCIAL_ITEM_STATE).values(
            graph_id=graph_id, network="instagram", item_id=item_id, unit=UNIT,
            source_state=state, place=place, occurred_at=AT, asserted_at=AT,
        ))


async def test_a_claim_citing_a_place_tagged_post_keeps_presence_limits(scenario) -> None:
    scenario.policy = Policy(tuple(
        replace(room, location=room.primary_id == ROOM, persons=frozenset({PERSON}))
        for room in scenario.policy.rooms() if room.primary_id in (ROOM, OTHER_ROOM)
    ))
    scenario.persons = replace(scenario.persons, life360=(
        Life360Membership(PERSON, "generated-member", "generated-circle"),
    ))
    await scenario.social("tagged-post", PERSON, location="Generated Pier")
    await scenario.social("untagged-post", PERSON)
    # The pass read each tag; the source took it away before the claim was written.
    await scenario.social("removed-tag-post", PERSON, location="Generated Pier")
    await social_state(scenario, "removed-tag-post", "place")
    await scenario.social("later-tag-post", PERSON)
    await social_state(scenario, "later-tag-post", "place", "Generated Hill")
    await social_state(scenario, "later-tag-post", "place", "")
    await scenario.social("hidden-post", PERSON, location="Generated Pier")
    await social_state(scenario, "hidden-post", "hidden")
    limited = {"tagged", "removed-tag", "later-tag", "hidden"}
    for name in (*sorted(limited), "untagged"):
        await scenario.inferred_claim(f"{name}-claim", f"{name}-post")
    claims = {f"{name}-claim" for name in limited}
    request = references(*sorted(claims), "untagged-claim")

    async def shown(room):
        result = await scenario.service().retrieve(room, request, replace(BOUNDS, depth=0))
        assert result.status in ("ok", "partial") and result.cause is None, result
        return {row.graph_id for row in result.rows}

    assert await shown(READ) == {*claims, "untagged-claim"}
    assert await shown(replace(READ, conversation_id=OTHER_ROOM)) == {"untagged-claim"}
    scenario.persons = replace(scenario.persons, life360=())
    assert await shown(READ) == {"untagged-claim"}


async def test_a_unit_read_shows_where_a_post_was_taken(scenario):
    scenario.policy = Policy(tuple(
        replace(room, location=False) for room in scenario.policy.rooms()
    ))
    await scenario.social("tagged-post", PERSON, location="Generated Pier")

    async def content(room):
        result = await scenario.service().retrieve(room, references("tagged-post"), BOUNDS)
        (row,) = result.rows
        return row.content

    unit = await content(ReadingRoom("", "", expected_unit=UNIT, whole_unit=True))
    assert unit["location"] == "Generated Pier"
    assert "location" not in await content(READ)
