"""Room tools read their own unit's saved places through the shared store."""

from dataclasses import replace

import pytest
import sqlalchemy as sa

from nora.agent.room import Room
from nora.agent.tools import build_tool_specs
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.schema import PRESENCE_PLACES
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.obs.metrics import Metrics
from nora.persons import Life360Membership
from nora.policy import Conversation, Policy
from nora.subject import sandbox_as_of
from nora.testing import FakeRosterSource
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
    persons,  # noqa: F401 - pytest fixture
)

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


async def _tool_sees_place(store, people, registration, room_id, tool_name):
    route = _RecordingRoute()
    room = Room(
        platform="signal", conversation_id=room_id,
        roster_source=FakeRosterSource(groups={room_id: (MILES, GRANT, NORA)}),
        persons=people, self_ids=NORA,
    )
    tools = {spec.name: spec for spec in build_tool_specs(
        store=None, conversation_id=room_id, conversation_type="group",
        persons=people, deliverer=None, metrics=Metrics(), room=room,
        transit_source=None, presence_source=store, presence_circles=(CIRCLE,),
        route_source=route, unit_for=registration.scope.room_unit,
    )}
    if tool_name == "where_is":
        result = await tools[tool_name].call("Miles")
        assert result["status"] == "ok"
        return _LABEL in str(result)
    if tool_name == "saved_places":
        result = await tools[tool_name].call()
        assert result["status"] == "ok"
        return _LABEL in result["names"]
    result = await tools[tool_name].call(origin=_LABEL, destination="Generated public stop")
    assert result["status"] == "ok"
    return _LABEL.casefold() in (route.local_places or {})


@pytest.mark.parametrize("mode", ["live", "restored"])
@pytest.mark.parametrize("tool_name", ["where_is", "saved_places", "route"])
async def test_saved_place_revocation_never_substitutes_other_units_copy(
    clean_pg_url, pg_template, persons, tool_name, mode,  # noqa: F811 - pytest fixture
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
        intake = SqlMemoryIntake(engine, registration, graph)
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
    clean_pg_url, pg_template, persons,  # noqa: F811 - pytest fixture
):
    registration = _registration(persons, {"room-a": "unit-a"})
    engine = create_sql_engine(clean_pg_url)
    graph = SqlCognitiveGraph(engine)
    legacy = PresenceStore(engine)
    store = PresenceStore(engine, registration=registration, aggregate_graph=graph)
    try:
        place = _saved(_LABEL)
        await legacy.replace_places(circle_id=CIRCLE_ID, places=[place])
        assert await _tool_sees_place(store, persons, registration, "room-a", "saved_places")
        ambiguous = _registration(persons)
        assert not await _tool_sees_place(
            PresenceStore(engine, registration=ambiguous),
            persons, ambiguous, "room-a", "saved_places",
        )
        async with engine.connect() as conn:
            cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
        await store.replace_places(circle_id=CIRCLE_ID, places=[place])
        async with engine.connect() as conn:
            graph_id = await conn.scalar(sa.select(PRESENCE_PLACES.c.graph_id).where(
                PRESENCE_PLACES.c.unit == "unit-a",
            ))
        await SqlMemoryIntake(engine, registration, graph).forget(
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
                    held, persons, registration, "room-a", "saved_places",
                )
            finally:
                await held.aclose()
    finally:
        await store.aclose()
