"""Events on real Postgres: written through admission, read on a thread under the member
authority, with location's own rule of who may be told which saved place it is."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from nora.agent.egress import LeakGuard
from nora.doctrine.loader import Doctrine
from nora.domain.api import InvalidCursorError, ReadOutcome
from nora.domain.managed import room_scope_id
from nora.domain.models import PersonRef
from nora.domain.presence import SavedPlace
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.presence import PresenceStore
from nora.location import saved_place_ids
from nora.location.domain.places import place_handle
from nora.memory.adapters.threads_api import _to_item
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.memory.domain.threads import thread_address
from nora.memory.wire import admission
from nora.persons import Life360Membership, Persons
from nora.policy import Conversation, Policy
from nora.testing.room_slots import FakeRoomSlots
from tests.infra.test_graph_threads import DM_A, A, B, _Bindings, _Graph, _reads, _World
from tests.infra.test_graph_threads import record_lines as record_lines
from tests.infra.test_pass_leftovers import opening, wiring
from tests.infra.test_retrieval_scope import ROOM, UNIT, Scenario

CIRCLE = "circle-1"
NOW = datetime.now(UTC)
SOON = (NOW + timedelta(days=3)).replace(microsecond=0)


class _Events(_World):
    """The threads' world, whose passes may say when and where."""

    async def intention(self, room: str, **op: Any) -> str:
        shown = (*op.get("citations", ()), *((op["base"],) if "base" in op else ()))
        proposal = parse_intention_operation(opening(**op), self.context(room), events=True)
        return await self.admit(proposal, room, shown)

    async def refused(self, room: str, **op: Any) -> Any:
        shown = (*op.get("citations", ()), *((op["base"],) if "base" in op else ()))
        proposal = parse_intention_operation(opening(**op), self.context(room), events=True)
        result = await self.services.admission.admit([proposal], self.context(room), shown)
        return result.outcomes[0].reason, result.outcomes[0].field


@pytest.fixture
async def scenario(clean_pg_url: str) -> AsyncIterator[Scenario]:
    engine = create_sql_engine(clean_pg_url)
    rooms = tuple(
        Conversation("signal", frozenset({key}), persons, primary_id=key, unit=UNIT, location=True)
        for key, persons in ((ROOM, frozenset({A, B})), (DM_A, frozenset({A})))
    )
    policy = Policy(rooms, _by_id={("signal", room.primary_id): room for room in rooms})
    persons = Persons(
        {A: PersonRef(A, "A"), B: PersonRef(B, "B")}, {("signal", DM_A): A},
        life360=tuple(Life360Membership(p, f"member-{p}", CIRCLE) for p in (A, B)))
    found = Scenario(engine, persons, policy)
    registration = SqlItemRegistration(
        RegistrationScope(policy, persons), RuntimeRevisions({}, policy, persons))
    try:
        await record_lines(found, {ROOM: A}, {DM_A: A})
        await PresenceStore(
            engine, registration=registration, aggregate_graph=found.graph,
        ).replace_places(circle_id=CIRCLE, observed_persons=(A, B), places=[
            SavedPlace(CIRCLE, key, name, 1.0, 1.0, 1, radius_m=50.0)
            for key, name in (("p1", "Harbour Lane"), ("p2", "Twin"), ("p3", "twin"))])
        yield found
    finally:
        await engine.dispose()


@pytest.fixture
async def world(scenario: Scenario) -> _Events:
    services, acts = wiring(scenario)
    services.admission = _admission(scenario, events=True)
    return _Events(scenario, services, acts)


def _admission(scenario: Scenario, *, events: bool) -> Any:
    return admission(
        scenario.engine, scenario.persons, scenario.policy,
        LeakGuard(Doctrine((), "", "", "fixture", "", 0), "fixture-canary"), content_checks=False,
        room_slots=FakeRoomSlots({}), timezone="Europe/London", intention_events=events)


def _threads(scenario: Scenario, *sharing: str, broken: bool = False) -> Any:
    """The threads' read, where `sharing` share the saved places' circle now."""

    async def _circles() -> dict[str, frozenset[str]]:
        if broken:
            raise RuntimeError("circles unread")
        return {CIRCLE: frozenset(sharing)}

    async def _rooms(_viewer: str) -> frozenset[tuple[str, str]]:
        return frozenset({("signal", ROOM)})

    async def _members(scope: Any) -> tuple[Any, ...]:
        assert scope.id == room_scope_id("signal", ROOM)
        return tuple(SimpleNamespace(person_id=person) for person in (A, B))

    async def _same(person: str) -> str:
        return person

    return _reads(_Graph(scenario), bindings=_Bindings(), place_ids=saved_place_ids(
        store=SimpleNamespace(), named_rooms=_rooms, current_circles=_circles,  # type: ignore[arg-type]
        bindings=SimpleNamespace(members_of=_members, canonical_person=_same),  # type: ignore[arg-type]
        location_unit=lambda _platform, _room: UNIT))


async def _event(reads: Any, viewer: str, key: str) -> Any:
    read = await reads.get_thread(viewer, thread_id=thread_address(UNIT, key))
    assert read.outcome is ReadOutcome.OK, read
    return read.payload.event


async def _coming(reads: Any, viewer: str = A, since: datetime = NOW, **more: Any) -> list[str]:
    read = await reads.list_threads(viewer, unit=UNIT, since=since, **more)
    assert read.outcome is ReadOutcome.OK, read
    return [thread.text for thread in read.payload.items]


async def test_a_thread_says_a_day_without_an_hour_and_who_asked(world, scenario):
    said = await world.message("msg-ask", "Dinner on that evening?", person=B)
    key = await world.intention(ROOM, citations=[said], event={
        "date": "2027-03-28", "part_of_day": "evening", "created_by": B})
    read = await _threads(scenario, A, B).get_thread(A, thread_id=thread_address(UNIT, key))
    assert _to_item(read.payload).model_dump(mode="json")["event"] == {
        "since": None, "until": None, "date": "2027-03-28", "part_of_day": "evening",
        "places": [], "created_by": {"id": B, "name": "B"}}
    assert {person.id for person in read.payload.people} == {B}
    # The clocks go forward that night, so the day ends an hour earlier by UTC.
    ends = datetime(2027, 3, 28, 23, tzinfo=UTC)
    reads = _threads(scenario, A, B)
    assert len(await _coming(reads, since=ends - timedelta(seconds=1))) == 1
    assert await _coming(reads, since=ends) == []


async def test_a_saved_place_is_told_only_to_who_shares_its_circle_now(world, scenario):
    said = await world.message("msg-where", "Harbour Lane, the twin, or the pier?")
    key = await world.intention(ROOM, citations=[said], event={
        "since": SOON.isoformat(), "places": ["harbour lane", "Twin", "The pier"]})
    reads = _threads(scenario, A)
    # Two saved places are called Twin, so the name says neither.
    assert [(p.id, p.name) for p in (await _event(reads, A, key)).places] == [
        (place_handle(CIRCLE, "p1"), "harbour lane"), (None, "Twin"), (None, "The pier")]
    unknown = [(None, "harbour lane"), (None, "Twin"), (None, "The pier")]
    assert [(p.id, p.name) for p in (await _event(reads, B, key)).places] == unknown
    unread = _threads(scenario, A, broken=True)
    assert [(p.id, p.name) for p in (await _event(unread, A, key)).places] == unknown


async def test_moving_an_event_is_a_cited_revision_that_keeps_the_older_one(world, scenario):
    said = await world.message("msg-ask", "Dinner?", person=B)
    first = await world.intention(ROOM, citations=[said], event={
        "since": SOON.isoformat(), "places": ["The pier"], "created_by": B})
    later = (SOON + timedelta(days=1)).isoformat()
    moved = {"since": later, "places": ["The pier"]}
    assert await world.refused(ROOM, op="revise", base=first, event=moved) == (
        "missing_evidence", "event")
    news = await world.message("msg-move", "A day later then", person=A)
    second = await world.intention(ROOM, op="revise", base=first, citations=[news], event=moved)
    reads = _threads(scenario)
    event = await _event(reads, A, second)
    assert (event.since.isoformat(), event.created_by.id) == (later, B)
    # A revision that says nothing of it keeps it, also while events are off.
    world.services.admission = _admission(scenario, events=False)
    third = await world.admit(parse_intention_operation(
        opening(op="revise", base=second, content="Plan it"), world.context(ROOM)), ROOM, (second,))
    assert await _event(reads, A, third) == event
    async with scenario.engine.connect() as conn:
        held = dict((await conn.execute(sa.select(INTENTION.c.id, INTENTION.c.event))).all())
    assert held[first]["since"] == SOON.isoformat() and held[third] == held[second]


async def test_only_who_wrote_a_cited_message_asked_for_it(world):
    said = await world.message("msg-ask", "Dinner?", person=A)
    event = {"since": SOON.isoformat(), "created_by": B}
    assert await world.refused(ROOM, citations=[said], event=event) == (
        "invalid_field", "event.created_by")
    assert await world.refused(ROOM, event={"since": SOON.isoformat()}) == (
        "missing_evidence", "event")


async def test_what_is_coming_is_in_the_order_it_begins_and_leaves_with_its_end(world, scenario):
    said = await world.message("msg-ask", "Plans")
    hour = timedelta(hours=1)
    events = {
        "Later": {"since": (SOON + hour).isoformat()}, "Sooner": {"since": SOON.isoformat()},
        "Under way": {"since": (NOW - hour).isoformat(), "until": (NOW + hour).isoformat()},
        "Begun": {"since": (NOW - hour).isoformat()}, "No time": {"places": ["The pier"]},
    }
    keys = {text: await world.intention(ROOM, content=text, citations=[said], event=event)
            for text, event in events.items()}
    await world.intention(ROOM, content="No event")
    reads = _threads(scenario)
    assert await _coming(reads) == ["Under way", "Sooner", "Later"]
    assert await _coming(reads, until=SOON + hour) == ["Under way", "Sooner"]
    first = (await reads.list_threads(A, unit=UNIT, since=NOW, limit=2)).payload
    assert [t.text for t in first.items] == ["Under way", "Sooner"] and first.complete
    assert await _coming(reads, cursor=first.next_cursor) == ["Later"]
    with pytest.raises(InvalidCursorError):
        await reads.list_threads(A, unit=UNIT, cursor=first.next_cursor)
    # One that has begun is still an open thread; a dropped one is over and keeps its account.
    assert len((await reads.list_threads(A, unit=UNIT)).payload.items) == 6
    ended = await world.admit(parse_intention_operation(
        {"op": "drop", "base": keys["Sooner"]}, world.context(ROOM)), ROOM, (keys["Sooner"],))
    assert await _coming(reads) == ["Under way", "Later"]
    assert (await _event(reads, A, ended)).since == SOON
    removed = await world.intention(
        ROOM, op="revise", base=keys["Later"], content="Later", citations=[said], event=None)
    assert await _event(reads, A, removed) is None and await _coming(reads) == ["Under way"]


async def test_a_direct_rooms_event_is_its_holders_alone(world, scenario):
    said = await world.message("msg-dm", "My own errand", room=DM_A)
    key = await world.intention(DM_A, content="Errand", citations=[said], event={
        "since": SOON.isoformat(), "places": ["The pier"], "created_by": A})
    reads = _threads(scenario, A, B)
    assert await _coming(reads) == ["Errand"] and await _coming(reads, B) == []
    assert (await _event(reads, A, key)).places[0].name == "The pier"
    hidden = await reads.get_thread(B, thread_id=thread_address(UNIT, key))
    assert hidden.outcome is ReadOutcome.NOTHING_FOUND


async def test_while_events_are_off_every_stored_event_is_null(world, scenario):
    world.services.admission = _admission(scenario, events=False)
    key = await world.intention(ROOM)
    proposal = parse_intention_operation(
        opening(event={"date": "2027-03-28"}), world.context(ROOM), events=True)
    [refused] = (await world.services.admission.admit(
        [proposal], world.context(ROOM), ())).outcomes
    assert (refused.reason, refused.field) == ("invalid_field", "event")
    assert await _event(_threads(scenario), A, key) is None
    async with scenario.engine.connect() as conn:
        assert set(await conn.scalars(sa.select(INTENTION.c.event))) == {None}
