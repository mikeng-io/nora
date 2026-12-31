"""What a row said before Nora revised it, on real Postgres through the public door: told of what
goes on and what she means to do, and only where the viewer may see that version too."""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import DISPUTE, REGISTRY
from tests.infra.test_a_unit_that_is_off import at_time
from tests.infra.test_graph_holdings import (
    NOW,
    SENTENCE,
    A,
    B,
    _iso,
    ago,
    claim,
    door,
    forget,
    intention,
)
from tests.infra.test_graph_threads import DM_A
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_retrieval_scope import OTHER_ROOM, UNIT

__all__ = ["door"]


async def _revised(scenario: Any, key: str = "dinner", **was: Any) -> str:
    """A situation that replaced the version `was` two hours later."""
    fields = {"title": "Dinner at the pier", "summary": "At the pier at seven.", **was}
    await claim(scenario, f"{key}:was", state="superseded", at=ago(hours=5), **fields)
    now = {name: was[name] for name in ("part", "identities") if name in was}
    return await claim(scenario, key, at=ago(hours=3), replaces=f"{key}:was",
                       title="Dinner at the market", summary="At the market at seven.", **now)


async def _before(door: Any, key: str, viewer: str = A) -> Any:
    [row] = (await door.payload(viewer=viewer, ids=key))["items"]
    assert row["text"] == f"{SENTENCE}: {key}"
    return row["before"]


async def test_a_revised_matter_is_told_with_what_it_said_before(door, scenario):
    key = await _revised(scenario)
    [row] = (await door.payload(ids=key))["items"]
    assert row["written_at"] == _iso(ago(hours=3))
    assert row["before"] == {
        "text": f"{SENTENCE}: dinner:was", "title": "Dinner at the pier",
        "summary": "At the pier at seven.", "due_at": None, "written_at": _iso(ago(hours=5))}
    # Read alone it is the same row, and the version before is no row of its own.
    assert (await door.payload(f"/{key}"))["before"] == row["before"]
    assert (await door.payload(ids=f"{key},{key}:was"))["items"] == [row]


async def test_the_shape_says_when_it_was_written_and_nothing_of_before(door, scenario):
    key = await _revised(scenario)
    [row] = (await door.payload(since=_iso(ago(hours=4)), until=_iso(NOW)))["items"]
    assert (row["id"], row["written_at"], row["before"]) == (key, _iso(ago(hours=3)), None)
    assert "pier" not in await door.bytes_of(open="true")


async def test_an_intention_is_told_with_when_it_was_due(door, scenario):
    await intention(scenario, "remind:was", state="superseded", at=ago(hours=5),
                    **at_time(ago(hours=-20)))
    await intention(scenario, "remind", at=ago(hours=3), replaces="remind:was")
    before = await _before(door, "remind")
    assert (before["text"], before["due_at"]) == (
        f"{SENTENCE}: remind:was", _iso(ago(hours=-20)))


async def test_a_version_the_viewer_may_not_see_is_not_told(door, scenario):
    """B views the other room and A does not; and what A was told alone stays A's."""
    key = await _revised(scenario, room=OTHER_ROOM)
    alone = await _revised(scenario, "alone", room=DM_A)
    assert await _before(door, key, B) is not None
    assert await _before(door, key, A) is None
    assert await _before(door, alone, B) is None
    assert "pier" not in await door.bytes_of(f"/{key}", viewer=A)


@pytest.mark.parametrize("part", ["fact", "trait"])
async def test_an_old_belief_about_somebody_is_never_told(door, scenario, part):
    assert await _before(door, await _revised(scenario, part=part, identities=[A])) is None


@pytest.mark.parametrize("state", ["retired", "awaiting_weighing"])
async def test_only_a_version_that_gave_way_is_told(door, scenario, state):
    await claim(scenario, "matter:was", state=state, at=ago(hours=5))
    assert await _before(door, await claim(
        scenario, "matter", at=ago(hours=3), replaces="matter:was")) is None


async def test_a_version_somebody_disputed_is_not_told(door, scenario):
    key = await _revised(scenario)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="dispute:1", unit=UNIT, kind="item", table_name="dispute"))
        await conn.execute(sa.insert(DISPUTE).values(
            graph_id="dispute:1", unit=UNIT, author=B, claim_id=f"{key}:was",
            asserted_at=ago(hours=4)))
    assert await _before(door, key) is None


async def test_what_was_asked_to_be_forgotten_takes_its_revision_along(door, scenario):
    key = await _revised(scenario)
    await forget(scenario, f"{key}:was")
    _, body = await door.get(ids=key)
    assert (body["outcome"], body["payload"]) == ("nothing_found", None)
