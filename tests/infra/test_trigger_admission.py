"""What admission accepts as an item-match trigger, against real Postgres."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert

from nora.config.reload import LivePolicy
from nora.infra.sql.cognitive_graph_schema import ENTITY, REGISTRY
from nora.infra.sql.schema import (
    PRESENCE_DERIVED_PLACES,
    PRESENCE_FIXES,
    ROLLUP_BUILD,
    SOCIAL_POLL,
)
from nora.memory.app.admission import Stored
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import Condition, CreateIntention, Scope
from nora.memory.wire import admission
from nora.policy import Policy
from nora.testing.room_slots import FakeRoomSlots
from tests.builders import HONG_KONG
from tests.infra.test_cognitive_graph_admission import PASS, PERSON, _authority
from tests.infra.test_cognitive_graph_admission import engine as engine


async def _record(engine, at: datetime) -> None:
    """The person's position and Instagram posts are recorded; nothing else of theirs is."""
    ms = int(at.timestamp() * 1000)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PRESENCE_FIXES).values(
            circle_id="generated", person_id=PERSON.person_id, unit=PASS.unit, ts=ms, lat=0.0,
            lng=0.0, wire_state="live", recorded_at=ms))
        await conn.execute(sa.insert(REGISTRY).values(
            id="generated-poll", unit=PASS.unit, kind="item", table_name="social_poll"))
        await conn.execute(sa.insert(SOCIAL_POLL).values(
            network="instagram", person=PERSON.person_id, stage="probe", outcome="unchanged",
            unit=PASS.unit, graph_id="generated-poll", asserted_at=at))


async def _admit_trigger(engine, *, location: bool = True, about: str = PERSON.person_id,
                         recorded: timedelta | None = timedelta(), social: bool = True,
                         **value: object):
    if recorded is not None:
        await _record(engine, datetime.now(UTC) - recorded)
    persons, policy, guard = _authority()
    if not social:
        persons = replace(persons, _social_off=frozenset({PERSON.person_id}))

    def held(location: bool) -> Policy:
        return Policy(tuple(
            replace(room, persons=frozenset({PERSON.person_id}), location=location)
            if room.primary_id == "room-1" else room for room in policy.rooms()))

    live = LivePolicy(held(not location))
    service = admission(engine, persons, live, guard, content_checks=False,
                        room_slots=FakeRoomSlots({}), zone=HONG_KONG)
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


async def _place(engine, graph_id: str, person: str, build: int, **values: object) -> None:
    async with engine.begin() as conn:
        await conn.execute(pg_insert(REGISTRY).values(
            id=graph_id, unit=PASS.unit, kind="aggregate", table_name="presence_derived_places",
        ).on_conflict_do_nothing())
        await conn.execute(sa.insert(PRESENCE_DERIVED_PLACES).values(
            subject_id=person, circle_id="generated", lat=0.0, lng=0.0, radius_m=50.0,
            source_kind="home", place_confidence=1.0, first_seen_ts=1, last_seen_ts=1,
            build_id=build, build_lineage={}, graph_id=graph_id, unit=PASS.unit,
            identities=[person], **values))


@pytest.mark.parametrize(("value", "admitted"), [
    ("own-home", True), ("Generated Home", False), ("other-home", False), ("item-1", False),
    ("earlier-home", False), ("tombstoned-home", False),
], ids=["its-place", "a-name", "another-persons-place", "not-a-place", "only-in-an-earlier-build",
        "not-live"])
async def test_a_trigger_names_a_place_its_items_can_carry(engine, value, admitted) -> None:
    """Items carry a current place's graph ID: a trigger naming its label was admitted and
    never fired."""
    async with engine.begin() as conn:
        now, before = [await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="", status=status,
        ).returning(ROLLUP_BUILD.c.id)) for status in ("current", "superseded")]
    person = PERSON.person_id
    for build in (now, before):  # A rebuild keeps the graph ID of a place it finds again.
        await _place(engine, "own-home", person, build)
    await _place(engine, "other-home", "generated-other", now)
    await _place(engine, "earlier-home", person, before)
    await _place(engine, "tombstoned-home", person, now, state="tombstoned")
    assert await _admit_trigger(engine, where=[
        {"field": "place", "op": "equals", "value": value}]) == (
        (Stored("arrival"),) if admitted
        else (Refusal("unresolved_match", "trigger.value.where"),))


@pytest.mark.parametrize(("about", "named"), [
    ("admitted-page", True), ("retired-page", False), ("The event page", False),
])
async def test_a_watch_trigger_needs_an_entity_and_a_watch_on_it(engine, about, named) -> None:
    async with engine.begin() as conn:
        for id_, state in (("admitted-page", "admitted"), ("retired-page", "retired")):
            await conn.execute(sa.insert(REGISTRY).values(
                id=id_, unit=PASS.unit, kind="entity", table_name="entity"))
            await conn.execute(sa.insert(ENTITY).values(
                id=id_, unit=PASS.unit, kind="entity", basis="computed", name="Generated page",
                state=state, exposure="external", identities=[], lineage={}, writer="fixture",
                source_ref_kind="page", source_ref_value="https://public.example/x"))
    assert await _admit_trigger(engine, family="watch", kind="changed", about=about) == (
        (Refusal("unrecorded_match", "trigger.value.family"),) if named
        else (Refusal("unresolved_match", "trigger.value.about"),))


_NOW, _STOPPED = timedelta(), timedelta(days=8)
_POST = {"family": "social", "kind": "post"}


def _on(network: str) -> dict:
    return {**_POST, "where": [{"field": "network", "op": "equals", "value": network}]}


@pytest.mark.parametrize(("recorded", "value", "admitted"), [
    (_NOW, {"kind": "stay_ended"}, True),
    (None, {"kind": "stay_ended"}, False),
    (_STOPPED, {"kind": "stay_ended"}, False),
    (_NOW, _POST, True),
    (_NOW, _on("instagram"), True),
    (_NOW, _on("x"), False),
    (None, _POST, False),
    (_STOPPED, _POST, False),
], ids=["position", "no-position", "position-stopped", "posts", "its-network",
        "another-network", "no-posts", "posts-stopped"])
async def test_a_trigger_waits_only_for_what_something_records(
    engine, recorded, value, admitted,
) -> None:
    """An alert on posts nobody records was accepted, promised and never came due."""
    assert await _admit_trigger(engine, recorded=recorded, **value) == (
        (Stored("arrival"),) if admitted
        else (Refusal("unrecorded_match", "trigger.value.family"),))


@pytest.mark.parametrize(("value", "admitted"), [(_POST, False), ({"kind": "stay_ended"}, True)],
                         ids=["posts", "position"])
async def test_an_alert_on_posts_is_refused_once_their_author_switched_social_off(
    engine, value, admitted,
) -> None:
    """Their last poll is still recent, but no later post will be recorded."""
    assert await _admit_trigger(engine, social=False, **value) == (
        (Stored("arrival"),) if admitted
        else (Refusal("unrecorded_match", "trigger.value.family"),))


@pytest.mark.parametrize("value", [{"kind": "stay_ended"}, _POST], ids=["position", "posts"])
async def test_a_replay_sees_only_what_was_recorded_by_then(engine, value) -> None:
    then = datetime.now(UTC) - timedelta(days=1)
    replay = engine.execution_options(semantic_clock=lambda: then)
    assert await _admit_trigger(replay, **value) == (
        Refusal("unrecorded_match", "trigger.value.family"),)
