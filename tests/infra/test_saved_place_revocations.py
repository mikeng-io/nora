"""Room tools read their own unit's saved places through the shared store."""

from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa

from nora.agent.room import Room
from nora.agent.tool_deps import (
    LocationDeps,
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tool_specs
from nora.domain.rollup import FoldState
from nora.infra.sql import mobility as mobility_sql
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.mobility import SqlMobilityStore
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.schema import PRESENCE_DERIVED_PLACES, PRESENCE_PLACES, PRESENCE_STAYS
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.obs.metrics import Metrics
from nora.persons import Life360Membership
from nora.policy import Conversation, Policy
from nora.subject import sandbox_as_of
from nora.testing import FakeRosterSource
from tests.builders import HONG_KONG, room_lineage
from tests.infra.test_item_registration import _AT, _FixedRevisions
from tests.test_whereis import (
    CIRCLE,
    CIRCLE_ID,
    GRANT,
    MILES,
    NORA,
    NOW,
    _record,
    _RecordingRoute,
    _saved,
)
from tests.test_whereis import persons as persons
from tests.unit.test_routine_read import NOW as ROUTINE_NOW
from tests.unit.test_routine_read import _history

_ROLES = {"room-a": "unit-a", "room-b": "unit-b"}
_LABEL = "Generated private saved place"


def _registration(people, scope=_ROLES):
    people = replace(
        people, life360=(Life360Membership("miles_novak", "generated-member", CIRCLE_ID),),
    )
    rooms = tuple(
        Conversation("signal", frozenset({room}), CIRCLE.person_ids, primary_id=room, unit=unit)
        for room, unit in scope.items()
    )
    policy = Policy(rooms, _by_id={("signal", room.primary_id): room for room in rooms})
    return SqlItemRegistration(RegistrationScope(policy, people), _FixedRevisions())


def _lineage(people, registration, room_id):
    return room_lineage(people, room_id, circles=(CIRCLE,),
                        unit=registration.scope.room_unit("signal", room_id))


async def _tool_sees_place(store, people, registration, room_id, tool_name):
    route = _RecordingRoute()
    room = Room(
        platform="signal", conversation_id=room_id,
        roster_source=FakeRosterSource(groups={room_id: (MILES, GRANT, NORA)}),
        persons=people, self_ids=NORA,
    )
    tools = {
        spec.name: spec
        for spec in build_tool_specs(
            deps=ToolDeps(
                zone=HONG_KONG,
                turn=TurnDeps(
                    store=None,
                    conversation_id=room_id,
                    conversation_type="group",
                    persons=people,
                    deliverer=None,
                    metrics=Metrics(),
                    room=room,
                ),
                collaborators=ToolCollaborators(
                    location=LocationDeps(
                        presence_source=store, presence_circles=(CIRCLE,), route_source=route
                    ),
                    memory=MemoryDeps(lineage=_lineage(people, registration, room_id)),
                    runtime=RuntimeDeps(unit_for=registration.scope.room_unit),
                ),
            ),
        )
    }
    if tool_name == "location_read":
        result = await tools[tool_name].call("Miles")
        assert result["status"] == "ok"
        return _LABEL in str(result)
    if tool_name == "place_list":
        result = await tools[tool_name].call()
        assert result["status"] == "ok"
        return _LABEL in result["names"]
    result = await tools[tool_name].call(origin=_LABEL, destination="Generated public stop")
    assert result["status"] == "ok"
    return _LABEL.casefold() in (route.local_places or {})


@pytest.mark.parametrize("mode", ["live", "restored"])
@pytest.mark.parametrize("tool_name", ["location_read", "place_list", "route_search"])
async def test_saved_place_revocation_never_substitutes_other_units_copy(
    clean_pg_url, pg_template, persons, tool_name, mode,
):
    registration = _registration(persons)
    engine = create_sql_engine(clean_pg_url)
    graph = SqlCognitiveGraph(engine)
    store = PresenceStore(engine, registration=registration, aggregate_graph=graph)
    try:
        await _record(store, person="miles_novak", ts=NOW)
        await store.replace_places(circle_id=CIRCLE_ID, places=[_saved(_LABEL)])
        async with engine.connect() as conn:
            c = PRESENCE_PLACES.c
            copies = dict((await conn.execute(sa.select(c.unit, c.graph_id))).all())
            cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
        assert set(copies) == set(_ROLES.values())
        assert await _tool_sees_place(store, persons, registration, "room-a", tool_name)
        intake = SqlMemoryIntake(engine, registration, graph, zone=HONG_KONG)
        await intake.forget(
            unit="unit-a", author="miles_novak", targets=(copies["unit-a"],), at=_AT,
        )
        if mode == "live":
            assert not await _tool_sees_place(store, persons, registration, "room-a", tool_name)
            assert await _tool_sees_place(store, persons, registration, "room-b", tool_name)
        else:
            async with sandbox_as_of(
                clean_pg_url,
                cut,
                revocation_authority_url=clean_pg_url,
                template=pg_template,
            ) as (url, _report):
                held = PresenceStore(create_sql_engine(url), registration=registration)
                try:
                    assert not await _tool_sees_place(
                        held, persons, registration, "room-a", tool_name,
                    )
                    assert await _tool_sees_place(held, persons, registration, "room-b", tool_name)
                finally:
                    await held.aclose()
    finally:
        await store.aclose()


async def test_unplaced_saved_place_requires_unique_unit_and_current_visibility(
    clean_pg_url, pg_template, persons,
):
    registration = _registration(persons, {"room-a": "unit-a"})
    engine = create_sql_engine(clean_pg_url)
    graph = SqlCognitiveGraph(engine)
    legacy = PresenceStore(engine)
    store = PresenceStore(engine, registration=registration, aggregate_graph=graph)
    try:
        place = _saved(_LABEL)
        await legacy.replace_places(circle_id=CIRCLE_ID, places=[place])
        assert await _tool_sees_place(store, persons, registration, "room-a", "place_list")
        ambiguous = _registration(persons)
        assert not await _tool_sees_place(
            PresenceStore(engine, registration=ambiguous),
            persons, ambiguous, "room-a", "place_list",
        )
        async with engine.connect() as conn:
            cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
        await store.replace_places(circle_id=CIRCLE_ID, places=[place])
        async with engine.connect() as conn:
            graph_id = await conn.scalar(sa.select(PRESENCE_PLACES.c.graph_id).where(
                PRESENCE_PLACES.c.unit == "unit-a",
            ))
        await SqlMemoryIntake(engine, registration, graph, zone=HONG_KONG).forget(
            unit="unit-a", author="miles_novak", targets=(graph_id,), at=_AT,
        )
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _report):
            held = PresenceStore(create_sql_engine(url), registration=registration)
            try:
                assert not await _tool_sees_place(
                    held, persons, registration, "room-a", "place_list",
                )
            finally:
                await held.aclose()
    finally:
        await store.aclose()


def _mobility_tools(people, registration, store, room_id):
    route = _RecordingRoute()
    room = Room(
        platform="signal", conversation_id=room_id,
        roster_source=FakeRosterSource(groups={room_id: (MILES, GRANT, NORA)}),
        persons=people, self_ids=NORA,
    )
    tools = {
        spec.name: spec.call
        for spec in build_tool_specs(
            deps=ToolDeps(
                zone=HONG_KONG,
                turn=TurnDeps(
                    store=None,
                    conversation_id=room_id,
                    conversation_type="group",
                    persons=people,
                    deliverer=None,
                    metrics=Metrics(),
                    room=room,
                ),
                collaborators=ToolCollaborators(
                    location=LocationDeps(
                        presence_circles=(CIRCLE,), mobility=store, route_source=route
                    ),
                    memory=MemoryDeps(lineage=_lineage(people, registration, room_id)),
                    runtime=RuntimeDeps(
                        unit_for=registration.scope.room_unit, clock=lambda: ROUTINE_NOW
                    ),
                ),
            ),
        )
    }
    return tools, route


async def _assert_mobility_place(tools, route, name, latitude):
    past = await tools["location_query"](what="places", name="Grant")
    assert past["status"] == "ok", past
    [place] = past["people"][0]["places"]
    assert place["name"] == name and place["stay_count"] > 0
    future = await tools["routine_read"]("2026-09-08", 19, 23, name="Grant")
    assert future["people"][0]["usually_at"] == name
    directions = await tools["route_search"](origin=name, destination="Generated public stop")
    assert directions["status"] == "ok"
    assert route.local_places[name.casefold()].lat == latitude


async def _seed_mobility(mobility, label):
    build = await mobility._seed_build_for_test(current=True)
    writer = mobility.scoped(build)
    subject = "grant_carver"
    stays = [replace(stay, circle_id=CIRCLE_ID) for stay in _history(6)]
    await writer.commit_fold(subject_id=subject, stays=stays, trips=[], state=FoldState())
    for _, own in await writer.for_each_unit(subject_id=subject):
        place = await own.save_place(
            subject_id=subject, circle_id=CIRCLE_ID, place_id=None,
            lat=1.0, lng=2.0, radius_m=100.0, kind="home", confidence=1.0,
            label=label, saved_place_id="generated-place", first_seen_ts=stays[0].started_ts,
            last_seen_ts=stays[-1].ended_ts,
        )
        await own.relink_stays(
            subject_id=subject, links={stay.started_ts: place for stay in stays})


async def _assert_mobility_withheld(tools, *place_names):
    past = await tools["location_query"](what="places", name="Grant")
    future = await tools["routine_read"]("2026-09-08", 19, 23, name="Grant")
    for answer in (past, future):
        assert answer["status"] in {"unavailable", "nothing_found"}
        assert all(name not in str(answer) for name in place_names)


async def test_mobility_tools_do_not_substitute_a_forgotten_unit_copy(
    clean_pg_url, pg_template, persons,
):
    registration = _registration(persons)
    engine = create_sql_engine(clean_pg_url)
    mobility = SqlMobilityStore(engine, registration=registration, tz_name=HONG_KONG.key)
    first_name, second_name = "Generated north place", "Generated south place"
    try:
        await _seed_mobility(mobility, first_name)
        p = PRESENCE_DERIVED_PLACES
        async with engine.begin() as conn:
            await conn.execute(sa.update(p).where(p.c.unit == "unit-b").values(
                label=second_name, lat=3.0,
            ))
            graph_id = await conn.scalar(sa.select(p.c.graph_id).where(p.c.unit == "unit-a"))

        left, left_route = _mobility_tools(persons, registration, mobility, "room-a")
        await _assert_mobility_place(left, left_route, first_name, 1.0)
        async with engine.connect() as conn:
            cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
        await SqlMemoryIntake(engine, registration, SqlCognitiveGraph(engine),
                              zone=HONG_KONG).forget(
            unit="unit-a", author="grant_carver", targets=(graph_id,), at=_AT,
        )
        await _assert_mobility_withheld(left, first_name, second_name)
        assert (await left["route_search"](origin=first_name, destination="Generated public stop"))[
            "status"
        ] == "refused"

        right, right_route = _mobility_tools(persons, registration, mobility, "room-b")
        await _assert_mobility_place(right, right_route, second_name, 3.0)
        async with sandbox_as_of(
            clean_pg_url, cut, template=pg_template, revocation_authority_url=clean_pg_url,
        ) as (url, _report):
            held = SqlMobilityStore(
                create_sql_engine(url), registration=registration, tz_name=HONG_KONG.key)
            try:
                left, _ = _mobility_tools(persons, registration, held, "room-a")
                right, right_route = _mobility_tools(persons, registration, held, "room-b")
                await _assert_mobility_withheld(left, first_name, second_name)
                await _assert_mobility_place(right, right_route, second_name, 3.0)
            finally:
                await held.aclose()
    finally:
        await engine.dispose()


async def test_unplaced_mobility_requires_one_registered_unit(clean_pg_url, persons):
    engine = create_sql_engine(clean_pg_url)
    try:
        await _seed_mobility(SqlMobilityStore(engine, tz_name=HONG_KONG.key), _LABEL)
        unique = _registration(persons, {"room-a": "unit-a"})
        ambiguous = _registration(persons)
        visible, route = _mobility_tools(
            persons, unique,
            SqlMobilityStore(engine, registration=unique, tz_name=HONG_KONG.key), "room-a",
        )
        refused, _ = _mobility_tools(
            persons, ambiguous,
            SqlMobilityStore(engine, registration=ambiguous, tz_name=HONG_KONG.key), "room-a",
        )
        await _assert_mobility_place(visible, route, _LABEL, 1.0)
        await _assert_mobility_withheld(refused, _LABEL)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("tool", ["location_query", "routine_read"])
async def test_mobility_refusal_uses_only_request_boundaries(
    clean_pg_url, persons, monkeypatch, tool,
):
    monkeypatch.setattr(mobility_sql, "time", SimpleNamespace(time=lambda: ROUTINE_NOW.timestamp()))
    registration = _registration(persons)
    engine = create_sql_engine(clean_pg_url)
    mobility = SqlMobilityStore(engine, registration=registration, tz_name=HONG_KONG.key)
    local = ZoneInfo("Asia/Hong_Kong")
    try:
        await _seed_mobility(mobility, _LABEL)
        stay = PRESENCE_STAYS.c
        async with engine.connect() as conn:
            forgotten = (await conn.execute(sa.select(
                stay.graph_id, stay.started_ts, stay.ended_ts,
            ).where(stay.unit == "unit-a").order_by(stay.started_ts).limit(1))).one()
            at = await conn.scalar(sa.select(sa.func.clock_timestamp()))
        start = datetime.fromtimestamp(forgotten.started_ts / 1000, local)
        end = datetime.fromtimestamp(forgotten.ended_ts / 1000, local)
        left, _ = _mobility_tools(persons, registration, mobility, "room-a")
        right, _ = _mobility_tools(persons, registration, mobility, "room-b")
        if tool == "location_query":
            params = {"what": "day", "date": start.date().isoformat(), "name": "Grant"}
            request_start = start.replace(hour=0, minute=0, second=0)
            request_end = request_start + timedelta(days=1)
        else:
            params = {"date": "2026-09-08", "from_hour": 19, "to_hour": 23, "name": "Grant"}
            request_start = datetime(2026, 9, 8, 19, tzinfo=local)
            request_end = request_start.replace(hour=23)
        before = await left[tool](**params)
        assert before["status"] == "ok" and before["people"], before
        await SqlMemoryIntake(engine, registration, SqlCognitiveGraph(engine),
                              zone=HONG_KONG).forget(
            unit="unit-a", author="grant_carver", targets=(forgotten.graph_id,), at=at,
        )
        answer = await left[tool](**params)
        assert answer["status"] == "unavailable" and not answer.get("people"), answer
        assert answer["unavailable_windows"] == [{
            "person": before["people"][0]["person"],
            "from": request_start.isoformat(), "to": request_end.isoformat(),
        }], answer
        assert start.isoformat() not in str(answer) and end.isoformat() not in str(answer)
        assert _LABEL not in str(answer) and "duration" not in str(answer)
        clean = await right[tool](**params)
        assert clean == before, clean
    finally:
        await engine.dispose()
