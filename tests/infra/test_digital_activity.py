"""Generated account mappings through the collector, graph and actual tool closures."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
import sqlalchemy as sa

from nora import memory
from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.tools import build_tool_specs
from nora.app.activity import DigitalActivity
from nora.app.wake_floor import WakeRoomFloor
from nora.domain.activity import MILESTONES_PER_HOUR, Activity, ActivityObservation, Milestone
from nora.domain.blocks import ContextBlock
from nora.domain.lineage import LiveRoom
from nora.domain.models import PersonRef
from nora.infra.sql import create_sql_engine
from nora.infra.sql.activity import SqlActivityStore
from nora.infra.sql.activity_schema import COPLAY, EVENT, HEAD, SESSION
from nora.infra.sql.cognitive_graph_schema import EDGE, GRAPH_SEARCH, GRAPH_STIMULUS, REGISTRY
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing import FakeRosterSource
from nora.testing.activity import FakeActivitySource
from nora.testing.context_blocks import compose_fixture

BASE = datetime(2026, 2, 1, tzinfo=UTC)
GAME = Activity("playing", "Generated Game")
DIRECT = str(UUID(int=27))
ROOMS = {
    "first": ("north", "ab"),
    "second": ("north", "bc"),
    "third": ("south", "ac"),
    DIRECT: ("north", "a"),
}


def at(seconds):
    return BASE + timedelta(seconds=seconds)


def observation(person, second, *activities, visibility="observed", milestones=()):
    return ActivityObservation(
        "ea",
        person,
        at(second),
        visibility,
        "online" if second % 2 else "idle",
        activities,
        milestones,
    )


class World:
    def __init__(self, engine):
        self.engine = engine
        conversations = tuple(
            Conversation("signal", frozenset({key}), frozenset(ids), primary_id=key, unit=unit)
            for key, (unit, ids) in ROOMS.items()
        )
        policy = Policy(conversations, _by_id={("signal", c.primary_id): c for c in conversations})
        self.persons = Persons(
            {p: PersonRef(p, f"Member {p}") for p in "abcd"},
            {(source, p): p for p in "abc" for source in ("signal", "ea")}
            | {("signal", DIRECT): "a"},
        )
        self.access = IdentityAccess.for_files(self.persons, policy)
        self.graph = memory.wire.graph_query_engine(
            engine, self.access, LineagePolicy.from_policy(policy, access=self.access)
        )
        self.now = at(0)
        registration = SqlItemRegistration(
            RegistrationScope(policy, self.persons),
            RuntimeRevisions({}, policy, self.persons),
            clock=lambda: self.now,
        )
        self.store = SqlActivityStore(engine, registration)
        self.service = DigitalActivity(
            self.store, self.access, self.graph, (FakeActivitySource("ea", ()),)
        )

    async def feed(self, *observations):
        self.now = max(self.now, *(o.observed_at for o in observations))
        await self.service.collect(FakeActivitySource("ea", observations))

    def tools(self, key, *, extra=""):
        unit, ids = ROOMS[key]
        room = Room(
            platform="signal",
            conversation_id=key,
            persons=self.persons,
            tagger=self.persons.by_person[ids[0]],
            roster_source=FakeRosterSource(
                groups={
                    key: tuple(frozenset({p}) for p in ("ab" if key == DIRECT else ids + extra))
                }
            ),
        )
        specs = build_tool_specs(
            store=None,
            conversation_id=key,
            supplied_unit=unit,
            conversation_type="dm" if key == DIRECT else "group",
            persons=self.persons,
            metrics=Metrics(),
            room=room,
            rooms=SimpleNamespace(activity=self.service),
            deliverer=None,
            transit_source=None,
            clock=lambda: self.now,
        )
        return {s.name: s.call for s in specs}, room

    async def rows(self, table, *where):
        async with self.engine.connect() as conn:
            return (await conn.execute(sa.select(table).where(*where))).all()


@pytest.fixture
async def world(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        yield World(engine)
    finally:
        await engine.dispose()


async def test_flapping_and_mutable_status_stay_operational(world):
    await world.feed(
        *(
            observation("a", i, Activity("custom", str(i)), *((GAME,) if i % 2 else ()))
            for i in range(80)
        )
    )
    receipts = await world.rows(SOURCE_HEALTH)
    assert len(receipts) == 80 and receipts[0].units == ["north", "south"]
    assert (await world.rows(HEAD))[0].activities[0]["title"] == "79"
    await world.feed(observation("a", 80, GAME))
    assert not await world.rows(REGISTRY)
    assert not await world.rows(GRAPH_STIMULUS)
    await world.feed(observation("a", 140, GAME))
    assert len(await world.rows(EVENT)) == 2
    assert len(await world.rows(GRAPH_STIMULUS)) == 2


async def test_bounded_immutable_milestones(world):
    items = tuple(Milestone("unlock", str(i), f"Badge {i}") for i in range(30))
    await world.feed(
        observation("b", 50, GAME, milestones=(items[0],)),
        observation("b", 10, milestones=(*items, *items)),
        observation("b", 51, GAME, milestones=items),
    )
    assert (
        len(await world.rows(GRAPH_SEARCH, GRAPH_SEARCH.c.table_name == "activity_event"))
        == MILESTONES_PER_HOUR
    )
    assert len(await world.rows(EVENT)) == MILESTONES_PER_HOUR
    assert len(await world.rows(GRAPH_STIMULUS)) == MILESTONES_PER_HOUR
    assert (await world.rows(HEAD))[0].observed_at == at(51)


async def test_third_source_coalesces_and_cites_scoped_coplay(world):
    for person in "ab":
        await world.feed(
            *(observation(person, i, GAME) for i in (0, 30, 60, 70)),
            observation(person, 90),
            observation(person, 110, GAME),
            observation(person, 140),
            observation(person, 200),
        )
    sessions = await world.rows(SESSION)
    assert len(sessions) == 3
    assert len(await world.rows(GRAPH_SEARCH, GRAPH_SEARCH.c.table_name == "activity_session")) == 3
    assert not await world.rows(GRAPH_SEARCH, GRAPH_SEARCH.c.table_name == "activity_event")
    assert (
        len(
            await world.rows(
                EDGE, EDGE.c.type == "about", EDGE.c.src_id.in_([s.graph_id for s in sessions])
            )
        )
        == 6
    )
    assert all(s.valid_to == at(140) and s.coverage["state"] == "covered" for s in sessions)
    (pair,) = await world.rows(COPLAY)
    assert pair.identities == ["a", "b"] and pair.unit == "north"
    assert len(await world.rows(EDGE, EDGE.c.type == "cites")) == 10
    tools, _ = world.tools("first")
    result = await tools["activity_query"](at=at(80).isoformat())
    assert result["status"] == "ok", result
    assert len(result["timeline"]) == 2
    for room, visible in [("first", True), ("second", False), (DIRECT, False), ("third", False)]:
        unit, ids = ROOMS[room]
        reading = memory.ReadingRoom("signal", room, LiveRoom(frozenset(ids)), unit)
        async with world.graph.open_audience(
            reading,
            frozenset(),
            memory.GraphReadTime(world.now),
            memory.GraphReadBudget(10, 10, 1, 10, 10, 10),
        ) as read:
            opened = await read.open_rows((pair.graph_id,))
            assert opened.status == "ok"
            assert bool(opened.values) is visible


async def test_outage_neither_settles_nor_ends_a_session(world):
    await world.feed(
        observation("b", 0, GAME),
        observation("b", 30, visibility="unavailable"),
        observation("b", 60, GAME),
        observation("b", 120, GAME),
        observation("b", 150),
        observation("b", 180, visibility="unavailable"),
        observation("b", 230, GAME),
    )
    (session,) = await world.rows(SESSION)
    assert session.valid_from == at(60) and session.valid_to is None
    assert [row.event for row in await world.rows(EVENT)] == ["session_began"]


async def test_outage_cannot_prove_absence(world):
    await world.feed(
        observation("b", 0), observation("b", 30, visibility="unavailable"), observation("b", 60)
    )
    tools, _ = world.tools("first")
    result = await tools["activity_query"](
        names=["Member b"], interval=[at(0).isoformat(), at(60).isoformat()]
    )
    assert result["coverage"][0]["coverage"] == "partial", result
    assert result["status"] == "unavailable"
    assert (await tools["activity_query"](names=["Member b"], at=at(0).isoformat()))["coverage"][0][
        "coverage"
    ] == "covered"


async def test_room_first_non_oracle(world):
    await world.feed(
        observation("a", 1, GAME),
        observation("b", 1, visibility="private_hidden"),
        observation("c", 1, visibility="unavailable"),
    )
    for key, outsider in [("first", "c"), ("second", "a"), ("third", "b"), (DIRECT, "b")]:
        tools, room = world.tools(key, extra="c" if key == "first" else "")
        for name, kwargs in [("activity_read", {}), ("activity_query", {"at": at(1).isoformat()})]:
            missing = await tools[name](names=["Unknown"], **kwargs)
            assert missing["status"] == "nothing_found"
            assert await tools[name](names=[f"Member {outsider}"], **kwargs) == missing
        live = await tools["activity_read"]()
        assert {p["person"] for p in live["people"]} == {f"Member {p}" for p in ROOMS[key][1]}
        past = await tools["activity_query"](at=at(1).isoformat())
        assert {row["person"] for row in past["coverage"]} == {f"Member {p}" for p in ROOMS[key][1]}
        block = await WakeRoomFloor._digital(
            SimpleNamespace(_presence=SimpleNamespace(activity=world.service), _room_at=None),
            ContextBlock("presence", compose_fixture("spatial")),
            ROOMS[key][0],
            [await room.scope()],
            world.now,
            "a" if key == DIRECT else None,
        )
        assert ("Generated Game" in str(block.body)) == ("a" in ROOMS[key][1])


async def test_routine_solo_start_is_recorded_only_and_history_is_ordered(world):
    await world.feed(
        observation("b", 0, GAME),
        observation("b", 60, GAME),
        observation("b", 90),
        observation("b", 150),
        observation("b", 180, GAME),
        observation("b", 240, GAME),
        observation("b", 120, milestones=(Milestone("unlock", "single", "Badge"),)),
    )
    beginnings = await world.rows(EVENT, EVENT.c.event == "session_began")
    assert {b.occurred_at: b.stimulates for b in beginnings} == {at(0): True, at(180): False}
    stimuli = await world.rows(GRAPH_STIMULUS)
    assert len(stimuli) == 3 and all(s.kind == "new_item" for s in stimuli)
    tools, _ = world.tools("first")
    result = await tools["activity_query"](
        names=["Member b"], interval=[at(80).isoformat(), at(210).isoformat()]
    )
    assert result["status"] == "ok", result
    assert [e["event"] for e in result["timeline"]] == ["session", "milestone", "session"]
    assert result["timeline"][1]["title"] == "Badge"
    assert result["timeline"][-1]["end"] is None
    await world.feed(observation("b", 300, visibility="unavailable"))
    assert len(await world.rows(EVENT, EVENT.c.event == "session_ended")) == 1
    world.now = at(500)
    missing = await tools["activity_query"](names=["Member b"], at=at(500).isoformat())
    assert missing["coverage"][0]["coverage"] == "unavailable"
    live = await tools["activity_read"](names=["Member b"])
    assert live["status"] == "unavailable" and "activities" not in live["people"][0]
