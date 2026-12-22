"""What admission accepts as an item-match trigger, against real Postgres."""

from __future__ import annotations

from dataclasses import replace

import pytest
import sqlalchemy as sa

from nora.config_reload import LivePolicy
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.schema import PRESENCE_DERIVED_PLACES, ROLLUP_BUILD
from nora.memory.app.admission import Stored
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import Condition, CreateIntention, Scope
from nora.memory.wire import admission
from nora.policy import Policy
from nora.testing.room_slots import FakeRoomSlots
from tests.infra.test_cognitive_graph_admission import PASS, PERSON, _authority
from tests.infra.test_cognitive_graph_admission import engine as engine


async def _admit_trigger(engine, *, location: bool = True, about: str = PERSON.person_id,
                         **value: object):
    persons, policy, guard = _authority()
    def held(location: bool) -> Policy:
        return Policy(tuple(
            replace(room, persons=frozenset({PERSON.person_id}), location=location)
            if room.primary_id == "room-1" else room for room in policy.rooms()))

    live = LivePolicy(held(not location))
    service = admission(engine, persons, live, guard, content_checks=False,
                        room_slots=FakeRoomSlots({}))
    live.swap(held(location))  # The policy file reloads after start.
    proposal = CreateIntention(
        content="Say hello when they get home.", id="arrival", basis="committed", owner="nora",
        owed_to=PERSON.person_id, form="achieve", delivery_mode="choose_moment",
        condition=Condition("act_event", {"own_delivery": True}),
        trigger={"kind": "condition", "form": "item_match", "value": {
            "family": "presence", "about": about, "kind": "stay_began", **value}},
        scope=Scope(PASS.unit), citations=("item-1",),
    )
    result = await service.admit((proposal,), replace(PASS, occasion="called"), ("item-1",))
    return result.outcomes


@pytest.mark.parametrize("location", [True, False])
async def test_a_presence_trigger_delivers_only_to_a_room_with_location(engine, location) -> None:
    assert await _admit_trigger(engine, location=location, about=PERSON.person_id) == (
        (Stored("arrival"),) if location else (Refusal("scope_widening", "trigger.value.family"),))


async def test_a_trigger_names_the_identity_its_items_are_recorded_under(engine) -> None:
    """Items carry a canonical identity: a trigger naming anything else would never match."""
    assert await _admit_trigger(engine, location=True, about="nobody-generated") == (
        Refusal("unresolved_identity", "trigger.value.about"),)


async def _place(engine, graph_id: str, person: str) -> None:
    async with engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="", status="superseded",
        ).returning(ROLLUP_BUILD.c.id))
        await conn.execute(sa.insert(REGISTRY).values(
            id=graph_id, unit=PASS.unit, kind="aggregate", table_name="presence_derived_places"))
        await conn.execute(sa.insert(PRESENCE_DERIVED_PLACES).values(
            subject_id=person, circle_id="generated", lat=0.0, lng=0.0, radius_m=50.0,
            source_kind="home", place_confidence=1.0, first_seen_ts=1, last_seen_ts=1,
            build_id=build, build_lineage={}, graph_id=graph_id, unit=PASS.unit,
            identities=[person]))


@pytest.mark.parametrize(("value", "admitted"), [
    ("own-home", True), ("Generated Home", False), ("other-home", False), ("item-1", False),
], ids=["its-place", "a-name", "another-persons-place", "not-a-place"])
async def test_a_trigger_names_a_place_its_items_can_carry(engine, value, admitted) -> None:
    """Items carry a place's graph ID: a trigger naming its label was admitted and never fired."""
    await _place(engine, "own-home", PERSON.person_id)
    await _place(engine, "other-home", "generated-other")
    assert await _admit_trigger(engine, where=[
        {"field": "place", "op": "equals", "value": value}]) == (
        (Stored("arrival"),) if admitted
        else (Refusal("unresolved_match", "trigger.value.where"),))


async def test_a_watch_trigger_names_an_entity(engine) -> None:
    assert await _admit_trigger(engine, family="watch", kind="changed", about="The event page") == (
        Refusal("unresolved_match", "trigger.value.about"),)
