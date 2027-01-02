"""Generated account mappings through the collector, graph and actual tool closures."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
import sqlalchemy as sa

from nora import memory
from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.tool_deps import (
    ConversationDeps,
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tool_specs
from nora.app.activity import DigitalActivity
from nora.app.wake_floor import WakeRoomFloor
from nora.domain.activity import MILESTONES_PER_HOUR, Activity, ActivityObservation, Milestone
from nora.domain.blocks import ContextBlock
from nora.domain.graph_stimuli import EmissionPolicy
from nora.domain.lineage import PORTAL, LiveRoom
from nora.domain.models import PersonRef
from nora.domain.ports import VoiceChannelRef
from nora.domain.source_health import STATUS_SCOPE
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
from nora.platform.discord.discord_presence import DiscordActivity
from nora.policy import Conversation, Policy
from nora.testing import FakeRosterSource
from nora.testing.activity import FakeActivitySource
from nora.testing.context_blocks import compose_fixture
from nora.testing.online import FakeVoicePresenceSource
from tests.builders import HONG_KONG
from tests.contract.test_steam_presence_contract import (
    _PLAYERS,
    OTHER,
    PUBLIC,
    _SteamAdapter,
)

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


def observation(person, second, *activities, visibility="observed", milestones=(), source="ea"):
    return ActivityObservation(
        source,
        person,
        at(second),
        visibility,
        "online" if second % 2 else "idle",
        activities,
        milestones,
    )


class World:
    def __init__(self, engine, source="ea"):
        self.engine, self.source = engine, source
        conversations = tuple(
            Conversation("signal", frozenset({key}), frozenset(ids), primary_id=key, unit=unit)
            for key, (unit, ids) in ROOMS.items()
        )
        policy = Policy(conversations, _by_id={("signal", c.primary_id): c for c in conversations})
        self.policy = policy
        self.persons = Persons(
            {p: PersonRef(p, f"Member {p}") for p in "abcd"},
            {(platform, p): p for p in "abc" for platform in ("signal", source)}
            | {("signal", DIRECT): "a"},
        )
        self.access = IdentityAccess.for_files(self.persons, policy)
        self.lineage = lineage = LineagePolicy.from_policy(policy, access=self.access)
        self.graph = memory.wire.graph_query_engine(engine, self.access, lineage, zone=HONG_KONG)
        self.graph_tools = memory.wire.graph_read_tools(engine, self.access, lineage, None, None,
                                                        zone=HONG_KONG)
        self.now = at(0)
        registration = SqlItemRegistration(
            RegistrationScope(policy, self.persons),
            RuntimeRevisions({}, policy, self.persons),
            clock=lambda: self.now,
        )
        self.store = SqlActivityStore(engine, registration)
        self.service = DigitalActivity(
            self.store, self.access, self.graph, (FakeActivitySource(source, ()),)
        )

    async def feed(self, *observations):
        self.now = max(self.now, *(o.observed_at for o in observations))
        await self.service.collect(FakeActivitySource(self.source, observations))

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
                    deps=ToolDeps(
                        zone=HONG_KONG,
                        turn=TurnDeps(
                            store=None,
                            conversation_id=key,
                            supplied_unit=unit,
                            conversation_type="dm" if key == DIRECT else "group",
                            persons=self.persons,
                            metrics=Metrics(),
                            room=room,
                            deliverer=None,
                        ),
                        collaborators=ToolCollaborators(
                            memory=MemoryDeps(
                                graph_retrieval=self.graph_tools, lineage=self.lineage),
                            conversation=ConversationDeps(rooms=SimpleNamespace(activity=self.service)),
                            runtime=RuntimeDeps(clock=lambda: self.now),
                        ),
                    ),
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
    receipts = await world.rows(SOURCE_HEALTH, SOURCE_HEALTH.c.scope != STATUS_SCOPE)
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
            *(observation(person, i) for i in range(200, 441, 60)),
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
    for room, visible in [("first", True), ("second", True), (DIRECT, True), ("third", False)]:
        unit, ids = ROOMS[room]
        reading = memory.ReadingRoom("signal", room, LiveRoom(frozenset(ids)), unit)
        async with world.graph.open_audience(
            reading,
            frozenset(),
            memory.GraphReadTime(world.now),
            memory.GraphReadBudget(10, 10, 10, 10, 10),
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


async def test_an_activitys_times_are_told_in_her_zone(world):
    await world.feed(*(observation("a", i, GAME) for i in (0, 60, 90)))
    tools, _ = world.tools("first")
    [live] = [p for p in (await tools["activity_read"](names=["Member a"]))["people"]
              if "observed_at" in p]
    past = await tools["activity_query"](names=["Member a"], at=at(60).isoformat())
    [played] = past["timeline"]
    for told in (live["observed_at"], played["start"], played["last_confirmed_at"]):
        assert told.startswith("2026-02-01T08:0") and told.endswith("+08:00"), told


async def test_the_unit_is_told_of_its_people_and_a_name_outside_it_is_nobodys(world):
    await world.feed(
        observation("a", 1, GAME),
        observation("b", 1, visibility="private_hidden"),
        observation("c", 1, visibility="unavailable"),
    )
    for key, unit, outsider in [
        ("first", "abc", "d"), ("second", "abc", "d"), ("third", "ac", "b"), (DIRECT, "abc", "d"),
    ]:
        tools, room = world.tools(key)
        for name, kwargs in [("activity_read", {}), ("activity_query", {"at": at(1).isoformat()})]:
            missing = await tools[name](names=["Unknown"], **kwargs)
            assert missing["status"] == "nothing_found"
            assert await tools[name](names=[f"Member {outsider}"], **kwargs) == missing
            guest, _ = world.tools(key, extra="d")
            if key != DIRECT:
                assert await guest[name](names=["Member a"], **kwargs) == missing
                assert await guest[name](**kwargs) == missing
        live = await tools["activity_read"]()
        assert {p["person"] for p in live["people"]} == {f"Member {p}" for p in unit}
        past = await tools["activity_query"](at=at(1).isoformat())
        assert {row["person"] for row in past["coverage"]} == {f"Member {p}" for p in unit}
        block = await WakeRoomFloor._digital(
            SimpleNamespace(
                _presence=SimpleNamespace(activity=world.service),
                _room_at=None,
                _screen=lambda _: None,
            ),
            ContextBlock("presence", compose_fixture("spatial")),
            ROOMS[key][0],
            [await room.scope()],
            world.now.astimezone(HONG_KONG),
            "a" if key == DIRECT else None,
        )
        assert ("Generated Game" in str(block.body)) == ("a" in ROOMS[key][1])
        assert "at 2026-02-01T08:00+08:00: " in str(block.body)


async def test_routine_solo_start_is_recorded_only_and_history_is_ordered(world):
    await world.feed(
        observation("b", 0, GAME),
        observation("b", 60, GAME),
        observation("b", 90),
        *(observation("b", i) for i in range(150, 391, 60)),
        observation("b", 420, GAME),
        observation("b", 480, GAME),
        observation("b", 120, milestones=(Milestone("unlock", "single", "Badge"),)),
    )
    beginnings = await world.rows(EVENT, EVENT.c.event == "session_began")
    assert {b.occurred_at: b.stimulates for b in beginnings} == {at(0): True, at(420): False}
    stimuli = await world.rows(GRAPH_STIMULUS)
    assert len(stimuli) == 2 and all(s.kind == "new_item" for s in stimuli)
    tools, _ = world.tools("first")
    result = await tools["activity_query"](
        names=["Member b"], interval=[at(80).isoformat(), at(450).isoformat()]
    )
    assert result["status"] == "ok", result
    assert [e["event"] for e in result["timeline"]] == ["session", "milestone", "session"]
    assert result["timeline"][1]["title"] == "Badge"
    assert result["timeline"][-1]["end"] is None
    await world.feed(observation("b", 510, visibility="unavailable"))
    assert len(await world.rows(EVENT, EVENT.c.event == "session_ended")) == 1
    world.now = at(800)
    missing = await tools["activity_query"](names=["Member b"], at=at(800).isoformat())
    assert missing["coverage"][0]["coverage"] == "unavailable"
    live = await tools["activity_read"](names=["Member b"])
    assert live["status"] == "unavailable" and "activities" not in live["people"][0]


@pytest.mark.parametrize("offset", [0, 10])
async def test_two_accounts_keep_independent_sessions(world, monkeypatch, offset):
    server = _SteamAdapter()
    monkeypatch.setitem(
        _PLAYERS, OTHER, dict(_PLAYERS[PUBLIC], steamid=OTHER, gameextrainfo="Generated Alternate")
    )
    world.persons.index.update({("steam", key): "b" for key in (PUBLIC, OTHER)})
    await server.start()
    try:
        source = server.provider
        batch = [o async for o in source.observations(frozenset({PUBLIC, OTHER}))
                 if isinstance(o, ActivityObservation)]
        assert len(batch) == 2 and batch[0].observed_at == batch[1].observed_at
        world.service.sources = (source,)
        for second in range(0, 601, 60):
            world.now = at(second + offset)
            for i, item in enumerate(batch):
                await world.store.record(replace(item, observed_at=at(second + offset * i)))
        tools, _ = world.tools("first")
        live = await tools["activity_read"](names=["Member b"])
        assert len(live["people"]) == 1
        titles = {o.activities[0].title for o in batch}
        assert {a["title"] for p in live["people"] for a in p["activities"]} == titles
        result = await tools["activity_query"](names=["Member b"], at=at(300).isoformat())
        assert result["status"] == "ok"
        assert {s["title"] for s in result["timeline"]} == titles
        assert result["coverage"][0]["coverage"] == "covered"
    finally:
        await server.stop()


async def test_same_start_and_game_close_only_one_account(world):
    world.persons.index["ea", OTHER] = "b"
    for second in range(0, 421, 60):
        await world.feed(
            observation("b", second, GAME),
            observation(OTHER, second, *((GAME,) if second < 120 else ())),
        )
    sessions = await world.rows(SESSION)
    assert len(sessions) == 2 and {s.valid_to for s in sessions} == {None, at(120)}


async def test_unlinked_member_and_non_oracle(world):
    del world.persons.index["ea", "b"]
    await world.feed(observation("a", 0))
    tools, _ = world.tools("first")
    for name, args in (("activity_read", {}), ("activity_query", {"at": BASE.isoformat()})):
        result = await tools[name](names=["Member b"], **args)
        assert result["status"] == "unavailable"
        assert "not_linked" in str(result)
        missing = await tools[name](names=["Unknown"], **args)
        assert missing["status"] == "nothing_found"
        assert await tools[name](names=["Member d"], **args) == missing
    empty = await tools["activity_query"](names=["Member a"], at=BASE.isoformat())
    assert empty["status"] == "nothing_found" and empty["coverage"][0]["coverage"] == "covered"


async def test_outage_bound_is_not_play_time(world):
    await world.feed(
        *(observation("b", i, GAME) for i in (0, 60, 90)),
        observation("b", 120, visibility="unavailable"),
    )
    tools, _ = world.tools("first")
    world.now = at(4 * 3600)
    for recovered in (False, True):
        if recovered:
            await world.feed(*(observation("b", i) for i in range(28800, 29101, 60)))
        result = await tools["activity_query"](names=["Member b"], at=at(14400).isoformat())
        assert result["status"] == "unavailable", result
        (session,) = result["timeline"]
        assert session["coverage"] == "partial" and not session["end_confirmed"]
        assert datetime.fromisoformat(session["last_confirmed_at"]) == at(90)
        assert bool(session["end"]) == recovered
    assert not await world.rows(EVENT, EVENT.c.event == "session_ended", EVENT.c.stimulates)
    found = await tools["graph_search"](exact_terms=["Generated Game"])
    assert found["status"] == "ok", found
    rows = found["rows"]
    assert "end unconfirmed" in rows and "coverage outage" in rows, rows
    assert "T08:01+08:00" in rows and "T16:00" not in rows and "Valid to" not in rows, rows
    # N7: item-level graph_search must also never present recovery time as confirmed end of play.
    item_found = await tools["graph_search"](kind="item", person="b")
    assert item_found["status"] == "ok", item_found
    item_rows = item_found["rows"]
    assert "no longer observed at" in item_rows, item_rows
    assert "actual end is uncertain" in item_rows, item_rows
    assert "session_ended" not in item_rows, item_rows


async def test_music_toggles_coalesce_without_waking(world):
    music = Activity("listening", "Generated Track")
    await world.feed(
        *(
            observation("b", i, *((music,) if i < 21600 and i % 240 < 120 else ()))
            for i in range(0, 21901, 60)
        )
    )
    assert len(await world.rows(SESSION)) == 1
    assert len(await world.rows(EVENT)) == 2
    assert not await world.rows(GRAPH_STIMULUS)
    await world.feed(
        *(observation("b", i, music) for i in range(22000, 22601, 60)),
        *(observation("b", i) for i in range(22660, 22961, 60)),
    )
    (wake,) = await world.rows(EVENT, EVENT.c.stimulates)
    assert wake.event == "session_ended" and len(await world.rows(GRAPH_STIMULUS)) == 1


async def test_unit_change_and_unlink_retire_old_sessions(world, monkeypatch):
    scope = world.store.registration.scope
    original = scope.person_units

    async def expanded(person):
        return ("north", "south") if person == "b" else await original(person)

    await world.feed(observation("b", 0, GAME), observation("b", 60, GAME))
    monkeypatch.setattr(scope, "person_units", expanded)
    await world.feed(observation("b", 90, GAME), observation("b", 150, GAME))
    (old,) = await world.rows(SESSION, SESSION.c.valid_from == BASE)
    assert old.valid_to == at(60)
    assert len(await world.rows(SESSION, SESSION.c.valid_to.is_(None))) == 2
    del world.persons.index["ea", "b"]
    world.persons.index["ea", "replacement"] = "b"
    await world.feed(observation("replacement", 180))
    assert not await world.rows(SESSION, SESSION.c.valid_to.is_(None))
    world.now = at(3 * 86400)
    tools, _ = world.tools("first")
    later = await tools["activity_query"](names=["Member b"], at=world.now.isoformat())
    assert later["status"] == "unavailable" and not later["timeline"]


async def test_together_requires_fresh_head(world):
    voice = Activity("voice", "Voice", "generated")
    await world.feed(
        observation("a", 0, voice),
        observation("a", 60, voice),
        observation("b", 86400, voice),
        observation("b", 86460, voice),
    )
    (solo,) = await world.rows(EVENT, EVENT.c.person_id == "b")
    assert not solo.stimulates
    await world.feed(
        observation("a", 86500, voice),
        observation("c", 86500, voice),
        observation("c", 86560, voice),
    )
    (shared,) = await world.rows(EVENT, EVENT.c.person_id == "c", EVENT.c.unit == "south")
    assert shared.stimulates


async def test_voice_name_never_crosses_units(world):
    world.persons.index["discord", "a"] = "a"
    source = DiscordActivity(
        None,
        FakeVoicePresenceSource(
            channels={"a": VoiceChannelRef("generated-channel", "North Secret")}
        ),
    )
    world.service.sources = (source,)
    (_, item) = [o async for o in source.observations(frozenset({"a"}))]
    for second in (0, 60):
        world.now = at(second)
        await world.store.record(replace(item, observed_at=world.now))
    tools, _ = world.tools("third")
    live = await tools["activity_read"](names=["Member a"])
    past = await tools["activity_query"](names=["Member a"], at=at(30).isoformat())
    assert live["people"][0]["activities"] == [{"kind": "voice", "title": "Voice"}]
    assert past["timeline"][0]["title"] == "Voice"
    for table in (HEAD, SESSION, EVENT):
        rows = await world.rows(table)
        assert rows and "North Secret" not in str(rows)


async def test_partial_session_cannot_create_coplay(world):
    for person in "ab":
        await world.feed(
            observation(person, 0, GAME),
            observation(person, 60, GAME),
            observation(
                person, 90, GAME, visibility=("observed" if person == "a" else "unavailable")
            ),
            *(observation(person, i) for i in range(120, 421, 60)),
        )
    assert len(await world.rows(SESSION, SESSION.c.valid_to == at(120))) == 3
    assert not await world.rows(COPLAY)


async def test_unit_membership_and_written_unit_both_required(world, monkeypatch):
    await world.feed(observation("b", 10, GAME))
    people = {"b": "Member b"}
    live = world.service.live
    assert await live("south", people, at(10)) == []
    assert (await live("north", people, at(10)))[0]["activities"]
    assert (await live("north", people, at(9)))[0]["visibility"] == "unavailable"

    async def moved(person):
        return ("south",) if person == "b" else ()

    monkeypatch.setattr(world.store.registration.scope, "person_units", moved)
    assert await live("north", people, at(10)) == []
    assert (await live("south", people, at(10)))[0]["visibility"] == "unavailable"
    tools, _ = world.tools("third")
    wide = await tools["activity_query"](interval=[at(-8 * 86400).isoformat(), BASE.isoformat()])
    assert wide["status"] == "unavailable" and "seven days" in wide["note"]


async def test_outage_session_never_reads_as_confirmed_play_in_graph_search_or_after_resume(world):
    await world.feed(
        *(observation("b", i, GAME) for i in (0, 60, 90)),
        observation("b", 120, visibility="unavailable"),
    )
    tools, _ = world.tools("first")
    world.now = at(4 * 3600)
    before = await tools["activity_query"](names=["Member b"], at=at(14400).isoformat())
    assert before["status"] == "unavailable"

    # Same game resumes after an 8-hour outage, then closes.
    await world.feed(*(observation("b", i, GAME) for i in range(28800, 28981, 60)))
    world.now = at(29000)
    resumed = await tools["activity_query"](names=["Member b"], at=at(14400).isoformat())
    assert resumed["status"] == "unavailable", resumed
    span = await tools["activity_query"](
        names=["Member b"], interval=[at(7200).isoformat(), at(21600).isoformat()]
    )
    assert span["status"] == "unavailable", span

    # N9: open sessions must not expose stale start-time confirmation/coverage in graph_search.
    open_found = await tools["graph_search"](exact_terms=["Generated Game"])
    assert open_found["status"] == "ok", open_found
    assert "Last confirmed at" not in open_found["rows"] and "Coverage" not in open_found["rows"]

    await world.feed(*(observation("b", i) for i in range(29040, 29341, 60)))
    world.now = at(29400)
    closed = await tools["activity_query"](names=["Member b"], at=at(14400).isoformat())
    assert closed["status"] == "unavailable", closed

    # graph_search must not present the outage recovery time as confirmed play end.
    found = await tools["graph_search"](exact_terms=["Generated Game"])
    assert found["status"] == "ok", found
    rows = found["rows"]
    assert "end unconfirmed" in rows and "coverage outage" in rows, rows
    assert "08:04" not in rows and "Valid to" not in rows, rows


async def test_covered_closed_session_stays_ok_after_unlink(world):
    await world.feed(
        *(observation("b", i, GAME) for i in (0, 60, 120)),
        *(observation("b", i) for i in range(180, 481, 60)),
    )
    del world.persons.index["ea", "b"]
    tools, _ = world.tools("first")
    world.now = at(600)
    result = await tools["activity_query"](names=["Member b"], at=at(60).isoformat())
    assert result["status"] == "ok", result
    (session,) = result["timeline"]
    assert session["coverage"] == "covered" and session["end_confirmed"] is True
    assert result["coverage"] == [
        {"person": "Member b", "source": "ea", "coverage": "not_linked"}
    ]


async def test_emission_policy_controls_activity_event_stimuli(world):
    await world.feed(
        *(observation("b", i, GAME) for i in range(0, 601, 60)),
        *(observation("b", i) for i in range(660, 961, 60)),
    )
    stimuli = await world.rows(GRAPH_STIMULUS)
    assert [(s.source, s.platform, s.event_kind) for s in stimuli] == [
        ("activity_event", "ea", "session_began"),
        ("activity_event", "ea", "session_ended"),
    ]
    world.store.registration.emission = EmissionPolicy(
        rules={"activity_event:ea": {"session_ended": "record_only"}},
    )
    await world.feed(
        *(observation("b", i, GAME) for i in range(1200, 1801, 60)),
        *(observation("b", i) for i in range(1860, 2161, 60)),
    )
    assert len(await world.rows(GRAPH_STIMULUS)) == 2
    ends = await world.rows(EVENT, EVENT.c.event == "session_ended")
    assert [row.stimulates for row in sorted(ends, key=lambda r: r.id)] == [True, False]


async def test_whole_unit_read_excludes_dm_only_member_activity(world):
    dm_only = str(UUID(int=28))
    conversations = tuple(
        Conversation("signal", frozenset({key}), frozenset(ids), primary_id=key, unit=unit)
        for key, (unit, ids) in ({**ROOMS, dm_only: ("north", "d")}).items()
    )
    policy = Policy(conversations, _by_id={("signal", c.primary_id): c for c in conversations},
                    _primary="north")
    persons = Persons(
        world.persons.by_person,
        {**world.persons.index, ("signal", dm_only): "d", ("ea", "d"): "d"},
    )
    access = IdentityAccess.for_files(persons, policy)
    lineage = LineagePolicy.from_policy(policy, access=access)
    graph = memory.wire.graph_query_engine(world.engine, access, lineage, zone=HONG_KONG)
    registration = SqlItemRegistration(
        RegistrationScope(policy, persons),
        RuntimeRevisions({}, policy, persons),
        clock=lambda: world.now,
    )
    store = SqlActivityStore(world.engine, registration)
    service = DigitalActivity(store, access, graph, (FakeActivitySource("ea", ()),))
    for second in (0, 60, 90, 120, 180, 240, 300, 360, 420):
        world.now = at(second)
        activities = (GAME,) if second < 120 else ()
        await service.collect(FakeActivitySource("ea", (
            observation("b", second, *activities),
            observation("d", second, *activities),
        )))
    sessions = {row.person_id: row.graph_id for row in await world.rows(SESSION)}
    assert set(sessions) == {"b", "d"}
    (coplay,) = await world.rows(COPLAY)
    assert coplay.identities == ["b", "d"]
    budget = memory.GraphReadBudget(128, 128, 128, 128, 10)
    time = memory.GraphReadTime(world.now)
    ids = (sessions["b"], sessions["d"], coplay.graph_id)
    async with graph.open_audience(
        memory.ReadingRoom("", "", expected_unit="north", whole_unit=True),
        frozenset(), time, budget,
    ) as read:
        unit_resolved = {r.graph_id for r in (await read.resolve_rows(ids)).values}
    assert unit_resolved == {sessions["b"]}
    async with graph.open_audience(
        memory.ReadingRoom(PORTAL, "d", LiveRoom(frozenset({"d"}))),
        frozenset(), time, budget,
    ) as read:
        dm_resolved = {r.graph_id for r in (await read.resolve_rows(ids)).values}
    assert dm_resolved == {sessions["d"]}

    # Suspending a DM-only person drops their DM from direct_addresses(); whole-unit reads must
    # still exclude their sessions and co-play rows.
    suspended_persons = replace(persons, _suspended=frozenset({"d"}))
    suspended_access = IdentityAccess.for_files(suspended_persons, policy)
    assert dm_only not in await suspended_access.direct_addresses("signal")
    suspended_graph = memory.wire.graph_query_engine(
        world.engine, suspended_access, LineagePolicy.from_policy(policy, access=suspended_access),
        zone=HONG_KONG,
    )
    async with suspended_graph.open_audience(
        memory.ReadingRoom("", "", expected_unit="north", whole_unit=True),
        frozenset(), time, budget,
    ) as read:
        suspended_resolved = {r.graph_id for r in (await read.resolve_rows(ids)).values}
    assert suspended_resolved == {sessions["b"]}
