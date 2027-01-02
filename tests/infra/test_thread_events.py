"""Events on real Postgres: written through admission, read on a thread under the member
authority, with location's own rule of who may be told which saved place it is."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa

from nora.agent.egress import LeakGuard
from nora.doctrine.loader import Doctrine
from nora.domain.api import InvalidCursorError, ReadOutcome
from nora.domain.clearance import Clearance
from nora.domain.managed import room_scope_id
from nora.domain.models import PersonRef
from nora.domain.presence import SavedPlace
from nora.infra.sql.cognitive_graph_schema import INTENTION, REGISTRY
from nora.infra.sql.cognitive_graph_store import content_digest
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
    serve_every_unit,
)
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.schema import PRESENCE_DERIVED_PLACES, ROLLUP_BUILD
from nora.location import told_place_ids
from nora.location.adapters.place_store import SqlPlaceStore
from nora.location.domain.places import place_handle
from nora.location.domain.saved_places import PlaceAsk
from nora.location.wire import door_places, saved_place_names
from nora.memory.adapters.threads_api import _to_item
from nora.memory.app import threads
from nora.memory.domain.acts import Outcome
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.memory.domain.threads import thread_address
from nora.memory.wire import admission, condition_matcher
from nora.persons import Life360Membership, Persons
from nora.policy import Conversation, Policy
from nora.testing.room_slots import FakeRoomSlots
from tests.builders import HONG_KONG
from tests.infra.test_condition_matcher import _platform_act
from tests.infra.test_graph_threads import CANARY, DM_A, A, B, _Bindings, _Graph, _reads, _World
from tests.infra.test_graph_threads import record_lines as record_lines
from tests.infra.test_pass_leftovers import opening, wiring
from tests.infra.test_retrieval_scope import ROOM, UNIT, Scenario

CIRCLE = "circle-1"
NOW = datetime.now(UTC)
SOON = (NOW + timedelta(days=3)).replace(microsecond=0)


class _Events(_World):
    """The threads' world, whose passes may say when and where."""

    async def intention(self, room: str, **op: Any) -> str:
        shown = (*op.get("citations", ()), *op.get("serves", ()),
                 *((op["base"],) if "base" in op else ()))
        proposal = parse_intention_operation(opening(**op), self.context(room), events=True,
                                             zone=HONG_KONG)
        return await self.admit(proposal, room, shown)

    async def refused(self, room: str, **op: Any) -> Any:
        shown = (*op.get("citations", ()), *op.get("serves", ()),
                 *((op["base"],) if "base" in op else ()))
        proposal = parse_intention_operation(opening(**op), self.context(room), events=True,
                                             zone=HONG_KONG)
        result = await self.services.admission.admit([proposal], self.context(room), shown)
        return result.outcomes[0].reason, result.outcomes[0].field


@pytest.fixture
async def scenario(clean_pg_url: str) -> AsyncIterator[Scenario]:
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    rooms = tuple(
        Conversation("signal", frozenset({key}), persons, primary_id=key, unit=UNIT, location=True)
        for key, persons in ((ROOM, frozenset({A, B})),)
    )
    policy = Policy(rooms, _primary=UNIT,
                    _by_id={("signal", room.primary_id): room for room in rooms})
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
            for key, name in (("p1", "Harbour Lane"), ("p2", "Twin"), ("p3", "twin"),
                              ("p4", "Home"))])
        await _learn_homes(found, B, "p4")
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
        room_slots=FakeRoomSlots({}), zone=ZoneInfo("Europe/London"),
        event_places=saved_place_names(scenario.engine, tz_name=HONG_KONG.key) if events else None)


async def _learn_homes(scenario: Scenario, person: str, *place_ids: str) -> None:
    """The current rollup says `person` lives at these places of the provider's."""
    at = datetime(2026, 12, 1, tzinfo=UTC)
    ms = int(at.timestamp() * 1000)
    async with scenario.engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="generated", params_sha256="generated", status="current",
            through_ms=ms, detail={}).returning(ROLLUP_BUILD.c.id))
        for place_id in place_ids:
            key = f"generated-home-{build}-{place_id}"
            await conn.execute(sa.insert(REGISTRY).values(
                id=key, unit=UNIT, kind="aggregate", table_name="presence_derived_places"))
            await conn.execute(sa.insert(PRESENCE_DERIVED_PLACES).values(
                subject_id=person, circle_id=CIRCLE, lat=1.0, lng=1.0, radius_m=50.0,
                source_kind="home", place_confidence=0.9, saved_place_id=place_id,
                first_seen_ts=ms, last_seen_ts=ms, build_id=build, build_lineage={}, lineage={},
                graph_id=key, unit=UNIT, identities=[person], exposure="location",
                occurred_at=at, asserted_at=at, valid_from=at, valid_to=at))


async def _forget_homes(scenario: Scenario) -> None:
    """No rollup is current, so who lives where is not known."""
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(ROLLUP_BUILD).values(status="superseded"))


def _threads(
    scenario: Scenario, *sharing: str, broken: bool = False, members: tuple[str, ...] = (A, B),
    located: bool = True,
) -> Any:
    """The threads' read, where `sharing` share the circle now and `members` are of the unit."""

    async def _circles() -> dict[str, frozenset[str]]:
        if broken:
            raise RuntimeError("circles unread")
        return {CIRCLE: frozenset(sharing)}

    async def _pages(viewer: str, _unit: str | None = None) -> dict[str, Clearance]:
        return {UNIT: Clearance(
            frozenset(), frozenset({ROOM, f"signal:{ROOM}"}), unit=viewer in members,
            located=(frozenset({A, B}) & frozenset(sharing),) if located else (), oneself=viewer)}

    async def _rosters(scopes: Any) -> dict[Any, tuple[Any, ...]]:
        assert [scope.id for scope in scopes] == [room_scope_id("signal", ROOM)]
        return {scope: tuple(SimpleNamespace(person_id=person) for person in (A, B))
                for scope in scopes}

    async def _same(person: str) -> str:
        return person

    async def _units(person: str) -> tuple[str, ...]:
        return (UNIT,) if person in members else ()

    async def _nobody(_person: str) -> None:
        return None

    return _reads(_Graph(scenario), bindings=_Bindings(), place_ids=told_place_ids(door_places(
        scenario.engine, positions=SimpleNamespace(), clearances=_pages, current_circles=_circles,
        bindings=SimpleNamespace(
            rosters_of=_rosters, standings_of=_Bindings().standings_of,
            canonical_person=_same, person=_nobody),  # type: ignore[arg-type]
        member_units=_units, location_unit=lambda _platform, _room: UNIT,
        tz_name=HONG_KONG.key).reads))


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
        "places": [], "created_by": {"id": B, "name": "B"}, "due": False, "overdue": False}
    assert {person.id for person in read.payload.people} == {B}
    # The clocks go forward that night, so the day ends an hour earlier by UTC.
    ends = datetime(2027, 3, 28, 23, tzinfo=UTC)
    reads = _threads(scenario, A, B)
    assert len(await _coming(reads, since=ends - timedelta(seconds=1))) == 1
    assert await _coming(reads, since=ends) == []


async def test_a_place_of_a_circle_is_told_in_a_room_with_location_on(world, scenario):
    said = await world.message("msg-where", "Harbour Lane, the twin, or the pier?")
    key = await world.intention(ROOM, citations=[said], event={
        "since": SOON.isoformat(), "places": ["harbour lane", "Twin", "The pier"]})
    reads = _threads(scenario, A)
    # Two saved places are called Twin, so the name says neither.
    for viewer in (A, B):  # As Nora says it to either of them.
        assert [(p.id, p.name) for p in (await _event(reads, viewer, key)).places] == [
            (place_handle(CIRCLE, "p1"), "harbour lane"), (None, "Twin"), (None, "The pier")]
    unknown = [(None, "harbour lane"), (None, "Twin"), (None, "The pier")]
    off = _threads(scenario, A, located=False)
    assert [(p.id, p.name) for p in (await _event(off, B, key)).places] == unknown
    unread = _threads(scenario, A, broken=True)
    assert [(p.id, p.name) for p in (await _event(unread, A, key)).places] == unknown


async def test_a_place_somebody_lives_at_is_never_linked(world, scenario):
    said = await world.message("msg-home", "At home, or at Harbour Lane?")
    event = {"since": SOON.isoformat(), "places": ["home", "Harbour Lane"]}
    key = await world.intention(ROOM, citations=[said], event=event)
    lane = place_handle(CIRCLE, "p1")
    assert await _linked(scenario, key) == [(None, "home"), (lane, "Harbour Lane")]
    # Once somebody lives there, the next event no longer says which place it is.
    await _forget_homes(scenario)
    await _learn_homes(scenario, B, "p1", "p4")
    later = await world.intention(ROOM, citations=[said], event=event)
    assert await _linked(scenario, later) == [(None, "home"), (None, "Harbour Lane")]


async def test_nothing_of_the_providers_is_linked_while_nobody_knows_who_lives_where(
    world, scenario,
):
    await _forget_homes(scenario)
    said = await world.message("msg-where", "Harbour Lane")
    key = await world.intention(ROOM, citations=[said], event={
        "since": SOON.isoformat(), "places": ["Harbour Lane"]})
    assert await _linked(scenario, key) == [(None, "Harbour Lane")]


async def test_a_place_saved_for_the_unit_is_told_to_its_members_until_it_is_removed(
    world, scenario,
):
    store = SqlPlaceStore(scenario.engine, tz_name=HONG_KONG.key)
    ids = [(await store.save(A, PlaceAsk(
        id=str(uuid4()), kind="save_place", unit=UNIT, name=name, lat=1.0, lng=1.0))).subject
        for name in ("Climbing hall", "Harbour Lane")]
    said = await world.message("msg-where", "The climbing hall, or Harbour Lane?")
    key = await world.intention(ROOM, citations=[said], event={
        "since": SOON.isoformat(), "places": ["climbing hall", "Harbour Lane"]})
    # The provider's name wins over a person's.
    lane = place_handle(CIRCLE, "p1")
    assert await _linked(scenario, key) == [(ids[0], "climbing hall"), (lane, "Harbour Lane")]
    without = _threads(scenario, A, members=(B,))
    assert [p.id for p in (await _event(without, A, key)).places] == [None, lane]
    removed = await store.alter(A, PlaceAsk(
        id=str(uuid4()), kind="remove_place", subject=ids[0], revision=1), UNIT)
    assert removed.outcome == "complete"
    assert await _linked(scenario, key) == [(None, "climbing hall"), (lane, "Harbour Lane")]


async def _linked(scenario: Scenario, key: str) -> list[tuple[str | None, str | None]]:
    places = (await _event(_threads(scenario, A), A, key)).places
    return [(place.id, place.name) for place in places]


async def test_the_name_of_a_place_is_screened_as_every_word_of_a_thread_is(world, scenario):
    said = await world.message("msg-where", "The usual place")
    key = await world.intention(ROOM, citations=[said], event={
        "since": SOON.isoformat(), "places": [f"Pier {CANARY}", "The pier"]})
    reads = _threads(scenario, A)
    assert [p.name for p in (await _event(reads, A, key)).places] == [None, "The pier"]
    [listed] = (await reads.list_threads(A, unit=UNIT, since=NOW)).payload.items
    assert [p.name for p in listed.event.places] == [None, "The pier"]


async def test_places_are_looked_up_before_access_is_asked_again(world, scenario):
    said = await world.message("msg-where", "Harbour Lane")
    key = await world.intention(ROOM, citations=[said], event={
        "since": SOON.isoformat(), "places": ["Harbour Lane"]})
    graph = _Graph(scenario)
    held = graph.scopes[A]

    async def _leaves(_viewer: str, _places: Any) -> dict[Any, str]:
        graph.scopes[A] = replace(held, rooms=frozenset())
        return {}

    async def _never(_viewer: str, _places: Any) -> dict[Any, str]:
        await asyncio.Event().wait()
        return {}

    reads = _reads(graph, bindings=_Bindings(), place_ids=_leaves)
    # The viewer leaves the room while the places are looked up, so neither read is released.
    for read in (lambda: reads.get_thread(A, thread_id=thread_address(UNIT, key)),
                 lambda: reads.list_threads(A, unit=UNIT)):
        graph.scopes[A] = held
        assert (await read()).outcome is ReadOutcome.UNAVAILABLE
    # An answer that never comes withholds which place it is, and no thread.
    graph.scopes[A] = held
    slow = _reads(graph, bindings=_Bindings(), place_ids=_never, read_timeout=2.2)
    assert [(p.id, p.name) for p in (await _event(slow, A, key)).places] == [
        (None, "Harbour Lane")]


async def test_moving_an_event_is_a_cited_revision_that_keeps_the_older_one(world, scenario):
    said = await world.message("msg-ask", "Dinner?", person=B)
    other = await world.intention(ROOM, content="Another matter")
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
    # Who asked for it is said again or left out, and never becomes somebody else.
    again = {"op": "revise", "base": second, "citations": [news]}
    assert await world.refused(ROOM, **again, event={**moved, "created_by": A}) == (
        "illegal_transition", "event.created_by")
    assert await world.refused(ROOM, **again, event={**moved, "created_by": "nobody"}) == (
        "unresolved_identity", "event.created_by")
    second = await world.intention(ROOM, **again, event={**moved, "created_by": B})
    # A revision that says nothing of it keeps it, also while events are off.
    world.services.admission = _admission(scenario, events=False)
    third = await world.admit(parse_intention_operation(
        opening(op="revise", base=second, content="Plan it"), world.context(ROOM),
        zone=HONG_KONG), ROOM, (second,))
    assert await _event(reads, A, third) == event
    # Nor is a step refused for one it holds, since nothing here could take it off.
    step = await world.admit(parse_intention_operation(
        opening(op="revise", base=third, serves=[other]), world.context(ROOM),
        zone=HONG_KONG), ROOM,
        (third, other))
    async with scenario.engine.connect() as conn:
        held = dict((await conn.execute(sa.select(INTENTION.c.id, INTENTION.c.event))).all())
    assert held[first]["since"] == SOON.isoformat() and held[step] == held[third] == held[second]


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
        {"op": "drop", "base": keys["Sooner"]}, world.context(ROOM),
        zone=HONG_KONG), ROOM, (keys["Sooner"],))
    assert await _coming(reads) == ["Under way", "Later"]
    assert (await _event(reads, A, ended)).since == SOON
    removed = await world.intention(
        ROOM, op="revise", base=keys["Later"], content="Later", citations=[said], event=None)
    assert await _event(reads, A, removed) is None and await _coming(reads) == ["Under way"]


async def test_a_reminder_that_was_sent_takes_nothing_out_of_what_is_coming(world, scenario):
    said = await world.message("msg-ask", "Dinner on Saturday, remind us on Friday")
    saturday = {"since": SOON.isoformat()}
    dinner = await world.intention(
        ROOM, content="Dinner", citations=[said], event=saturday,
        condition={"form": "untyped", "value": "The dinner is over"},
        deadline=(SOON + timedelta(days=1)).isoformat())
    step: dict[str, Any] = {
        "content": "Remind them of the dinner", "serves": [dinner], "delivery": "choose_moment",
        "trigger": {"kind": "time", "at": (SOON - timedelta(days=1)).isoformat(), "zone": "UTC"}}
    # The event is the dinner's: a step may not carry one, nor take one along when it becomes one.
    assert await world.refused(ROOM, **step, citations=[said], event=saturday) == (
        "illegal_endpoints", "event")
    alone = await world.intention(ROOM, content="Alone", citations=[said], event=saturday)
    assert await world.refused(ROOM, op="revise", base=alone, serves=[dinner]) == (
        "illegal_endpoints", "event")
    await world.intention(
        ROOM, op="revise", base=alone, content="Alone", serves=[dinner], citations=[said],
        event=None)
    reminder = await world.intention(ROOM, **step)
    reads = _threads(scenario)
    assert await _coming(reads) == ["Dinner"]
    act = _platform_act(destination=f"signal:{ROOM}")
    act = replace(act, authority=replace(act.authority, unit=UNIT, intention=reminder))
    assert await world.acts.reserve(act)
    await world.acts.observe(act, Outcome("done"))
    await condition_matcher(scenario.engine).run_once()
    async with scenario.engine.connect() as conn:
        states = dict((await conn.execute(sa.select(INTENTION.c.id, INTENTION.c.state))).all())
    assert (states[reminder], states[dinner]) == ("ended", "open")
    assert await _coming(reads) == ["Dinner"]


async def test_what_is_coming_is_asked_for_before_the_reads_bound(world, scenario, monkeypatch):
    monkeypatch.setattr(threads, "THREAD_BUDGET", replace(threads.THREAD_BUDGET, candidates=2))
    said = await world.message("msg-ask", "Plans")
    for n in range(4):
        await world.intention(ROOM, content=f"Plan {n}")
    await world.situation("Something is going on", ROOM, (said,))
    await world.intention(
        ROOM, content="Dinner", citations=[said], event={"since": SOON.isoformat()})
    reads = _threads(scenario)
    page = (await reads.list_threads(A, unit=UNIT, since=NOW)).payload
    assert ([thread.text for thread in page.items], page.complete) == (["Dinner"], True)
    assert not (await reads.list_threads(A, unit=UNIT)).payload.complete


@pytest.mark.parametrize("held", [
    {"date": "9999-12-31", "zone": "UTC"}, {"since": "some day"},
], ids=["no place in time", "unreadable"])
async def test_one_event_without_a_place_in_time_takes_no_list_away(world, scenario, held):
    said = await world.message("msg-ask", "Plans")
    event = {"since": SOON.isoformat()}
    await world.intention(ROOM, content="Dinner", citations=[said], event=event)
    broken = await world.intention(ROOM, content="Broken", citations=[said], event=event)
    reads = _threads(scenario)
    assert (await reads.list_threads(A, unit=UNIT, since=NOW)).payload.complete
    async with scenario.engine.begin() as conn:
        await conn.execute(
            sa.update(INTENTION).where(INTENTION.c.id == broken).values(event=held))
    page = (await reads.list_threads(A, unit=UNIT, since=NOW)).payload
    assert ([thread.text for thread in page.items], page.complete) == (["Dinner"], False)
    # The ordinary list needs no time, so the thread itself stays in it.
    ordinary = (await reads.list_threads(A, unit=UNIT)).payload
    assert {thread.text for thread in ordinary.items} == {"Dinner", "Broken"}
    assert ordinary.complete is ("since" not in held)


async def test_forgetting_an_intention_clears_its_event(world, scenario):
    said = await world.message("msg-ask", "Dinner?", person=B)
    key = await world.intention(ROOM, citations=[said], event={
        "since": SOON.isoformat(), "places": ["The pier"], "created_by": B})
    row = sa.select(INTENTION).where(INTENTION.c.id == key)
    async with scenario.engine.connect() as conn:
        held = (await conn.execute(row)).mappings().one()
    assert held["event"]
    digest = content_digest("intention", held)
    assert digest != content_digest("intention", {**held, "event": None})
    await scenario.graph.tombstone(INTENTION, row_id=key, unit=UNIT, content_hash=digest)
    async with scenario.engine.connect() as conn:
        assert (await conn.execute(row)).mappings().one()["event"] is None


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
        opening(event={"date": "2027-03-28"}), world.context(ROOM), events=True, zone=HONG_KONG)
    [refused] = (await world.services.admission.admit(
        [proposal], world.context(ROOM), ())).outcomes
    assert (refused.reason, refused.field) == ("invalid_field", "event")
    assert await _event(_threads(scenario), A, key) is None
    async with scenario.engine.connect() as conn:
        assert set(await conn.scalars(sa.select(INTENTION.c.event))) == {None}


async def test_a_home_and_a_name_of_two_places_are_saved_and_never_told(scenario):
    found = await saved_place_names(scenario.engine, tz_name=HONG_KONG.key)(
        UNIT, {CIRCLE: (A, B)}, ("Harbour Lane", "Twin", "Home", "Nowhere"))
    assert found == {"Harbour Lane": (CIRCLE, "p1"), "Twin": ("", ""), "Home": ("", "")}
