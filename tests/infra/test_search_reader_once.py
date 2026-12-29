"""One search determines its reader once, on a data snapshot that began before the answer."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from uuid import uuid4

import pytest

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.tool_deps import (
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tool_specs
from nora.domain.access_contract import ANYONE, Action, Effect, Identity, Statement, authored
from nora.domain.identity import Identifier
from nora.domain.lineage import ROW, Lineage, LiveRoom, RoomFacts, message
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import room_address
from nora.memory import wire
from nora.memory.adapters import query_engine
from nora.memory.adapters.retrieval_scope import RetrievalAccess
from nora.memory.adapters.tools import search as search_adapter
from nora.memory.domain.pass_inputs import PassScope
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import ReaderAuthority, ReadingRoom, RetrievalUnavailableError
from nora.obs.metrics import Metrics
from nora.people.app.managed_authority import AuthorityService
from nora.testing import FakeRosterSource
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry, FakeTopologySource
from nora.testing.query_embedder import FakeQueryEmbedder
from nora.testing.statement_record import FakeStatementRecord
from tests.fakes import SinkSender
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import (
    AT,
    OTHER_ROOM,
    ROOM,
    UNIT,
    scenario,  # noqa: F401
    write_edge,
)

STAYS, LEAVES = "generated-stays", "generated-leaves"
WORDS = "Generated telescope alignment"
_BUDGET = GraphReadBudget(anchors=32, candidates=128, revision_hops=8, edges=256, rows=32,
                          seconds=12)
_FACTS = tuple(RoomFacts("signal", frozenset({key}), UNIT, None, primary_id=key)
               for key in (ROOM, OTHER_ROOM))
_LINEAGE = LineagePolicy(rooms=_FACTS, _by_id={("signal", r.primary_id): r for r in _FACTS})


class _CountedGrants(FakeGrantStore):
    def __init__(self) -> None:
        super().__init__()
        self.asked = 0
        self.hang = None  # called, then waited on for ever

    async def ask(self, questions, registry):
        self.asked += 1
        if self.hang is not None:
            await self.hang()
        return await super().ask(questions, registry)


def _may(person, room, *actions):
    return tuple(Statement(person, action, room_address("signal", room), Effect.ALLOW, authored())
                 for action in actions)


@dataclass
class _World:
    """Two people in the searched room and in the room beside it, under managed access."""

    scenario: object
    access: IdentityAccess
    authority: AuthorityService
    statements: FakeStatementRecord
    grants: _CountedGrants

    async def change(self, **changed) -> None:
        await self.statements.change(operation_id=str(uuid4()), **changed)
        await self.authority.publish()

    async def take_away(self) -> None:
        """One of the two may no longer see the room beside."""
        await self.change(release=_may(Identity(LEAVES), OTHER_ROOM, Action.SPEAK, Action.VIEW))

    async def say_beside(self, key: str = "claim:beside") -> None:
        await self.scenario.claim(
            key, content={"text": WORDS}, origin_room=f"signal:{OTHER_ROOM}",
            lineage=Lineage.of({ROW: (message(f"signal:{OTHER_ROOM}"),)}).to_json(),
            exposure="external",
        )

    def tools(self, scope: PassScope | None = None):
        room = Room(
            platform="signal", conversation_id=ROOM, access=self.access,
            persons=self.access.persons_view(), tagger=None, self_ids=frozenset(),
            roster_source=FakeRosterSource(groups={ROOM: (
                frozenset({f"account-{STAYS}"}), frozenset({f"account-{LEAVES}"}))}),
        )
        return {spec.name: spec.call for spec in build_tool_specs(
                                                    deps=ToolDeps(
                                                        turn=TurnDeps(
                                                            store=None,
                                                            conversation_id=ROOM,
                                                            conversation_type="group",
                                                            room=room,
                                                            persons=self.access.persons_view(),
                                                            deliverer=SinkSender(),
                                                            metrics=Metrics(),
                                                            pass_scope=scope,
                                                        ),
                                                        collaborators=ToolCollaborators(
                                                            memory=MemoryDeps(graph_retrieval=wire.graph_read_tools(
                self.scenario.engine, self.access, _LINEAGE, FakeQueryEmbedder(), None)),
                                                            runtime=RuntimeDeps(clock=lambda: NOW),
                                                        ),
                                                    ),
                                                )}


@pytest.fixture
async def world(scenario) -> _World:
    bindings, statements, grants = FakeBindingStore(), FakeStatementRecord(), _CountedGrants()
    registry = FakeIdentityRegistry()
    topology = FakeTopologySource(
        rooms={f"signal/{room}": (UNIT, False) for room in (ROOM, OTHER_ROOM)},
        units={UNIT})
    for person in (STAYS, LEAVES):
        await bindings.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE),
            account=ManagedAccount(
                str(uuid4()), person, "signal",
                frozenset({Identifier("signal", "uuid", f"account-{person}")}),
                AccountState.BOUND))
        await registry.ensure_identity(
            external_id=person, traits={"display_name": person, "social": True})
        for room in (ROOM, OTHER_ROOM):
            await bindings.set_membership(
                person_id=person, scope=Scope(ScopeKind.ROOM, f"signal/{room}"),
                member=True, source="generated-source")
    authority = AuthorityService(bindings, statements, grants, topology)
    held = _World(scenario, IdentityAccess(
        bindings=bindings, authority=authority, topology=topology, registry=registry,
    ), authority, statements, grants)
    await held.change(add=tuple(
        statement for person in (STAYS, LEAVES) for room in (ROOM, OTHER_ROOM)
        for statement in _may(Identity(person), room, Action.SPEAK, Action.VIEW)))
    return held


@pytest.fixture
def before_the_snapshot(monkeypatch):
    """Let something happen just before the next search opens its data snapshot."""
    waiting = []
    opened = query_engine._read_snapshot

    @asynccontextmanager
    async def opening(*args, **kwargs):
        if waiting:
            await waiting.pop()()
        async with opened(*args, **kwargs) as conn:
            yield conn

    monkeypatch.setattr(query_engine, "_read_snapshot", opening)
    return waiting.append


SEARCHES = [
    pytest.param("graph_search", {"query": WORDS}, id="words"),
    pytest.param("graph_search", {"exact_terms": [WORDS]}, id="exact"),
    pytest.param("graph_search", {"query": WORDS, "person": STAYS}, id="words-and-person"),
    pytest.param("graph_search", {"person": STAYS}, id="person"),
    pytest.param("graph_search", {"text": WORDS, "sender": STAYS}, id="sender"),
    pytest.param("graph_read", {"id": "claim:here"}, id="read"),
    pytest.param("transcript_search", {"words": WORDS}, id="transcript"),
]


WHOLE_UNIT = PassScope(ReadingRoom("", "", expected_unit=UNIT, whole_unit=True), UNIT)


@pytest.mark.parametrize(("tool", "asked", "scope"), [
    *(pytest.param(*case.values, None, id=case.id) for case in SEARCHES),
    pytest.param("graph_search", {"query": WORDS}, WHOLE_UNIT, id="unit-words"),
    pytest.param("graph_search", {"query": WORDS, "person": STAYS}, WHOLE_UNIT, id="unit-person"),
])
async def test_a_search_asks_who_may_see_once(world, tool, asked, scope):
    await world.scenario.claim("claim:here", content={"text": WORDS}, identities=[STAYS])
    await world.scenario.entity("person-stays", pointer_kind="identity", pointer_ref=STAYS)
    await write_edge(world.scenario, "claim:here", "person-stays", "about")
    await world.scenario.item("item:here", WORDS, person=STAYS)
    world.grants.asked = 0
    found = await world.tools(scope)[tool](**asked)
    assert found["status"] in ("ok", "partial"), found
    assert world.grants.asked == 1


BESIDE = [
    pytest.param("graph_search", {"query": WORDS}, id="words"),
    pytest.param("graph_search", {"exact_terms": [WORDS]}, id="exact"),
    pytest.param("graph_read", {"id": "claim:beside"}, id="read"),
]


@pytest.mark.parametrize(("tool", "asked"), BESIDE)
async def test_a_right_taken_away_before_a_search_is_refused_in_it(world, tool, asked):
    await world.say_beside()
    call = world.tools()[tool]  # one set of tools: nothing of the first search serves the second
    assert (await call(**asked))["keys"] == [["claim", "claim:beside"]]
    await world.take_away()
    refused = await call(**asked)
    assert refused["status"] == "nothing_found" and refused["keys"] == []


@pytest.mark.parametrize(("tool", "asked"), BESIDE)
async def test_what_is_said_after_a_right_is_lost_is_not_shown(
    world, before_the_snapshot, tool, asked,
):
    before_the_snapshot(world.say_beside)
    call = world.tools()[tool]
    assert (await call(**asked))["keys"] == [["claim", "claim:beside"]]

    async def lose_the_room_then_speak():
        await world.take_away()
        await world.say_beside("claim:beside-later")

    before_the_snapshot(lose_the_room_then_speak)
    if tool == "graph_read":
        asked = {"id": "claim:beside-later"}
    refused = await call(**asked)
    assert refused["status"] == "nothing_found" and refused["keys"] == [], refused


async def test_words_said_after_a_room_opens_to_anyone_are_not_searched(world, before_the_snapshot):
    """A transcript search reads its own room, which has no known audience once anyone may look."""
    async def speak():
        await world.scenario.item("item:early", WORDS, person=STAYS)

    async def open_then_speak():
        await world.change(add=_may(ANYONE, ROOM, Action.VIEW))
        await world.scenario.item("item:late", WORDS, person=STAYS, at=AT + timedelta(seconds=1))

    search = world.tools()["transcript_search"]
    before_the_snapshot(speak)
    assert (await search(words=WORDS))["match_count"] == 1
    before_the_snapshot(open_then_speak)
    refused = await search(words=WORDS)
    assert refused["status"] == "unavailable" and "said_by" not in refused, refused


@pytest.mark.parametrize(("tool", "asked"), SEARCHES)
async def test_an_unavailable_answer_makes_the_search_unavailable(world, tool, asked):
    await world.scenario.claim("claim:here", content={"text": WORDS}, identities=[STAYS])
    await world.scenario.entity("person-stays", pointer_kind="identity", pointer_ref=STAYS)
    await write_edge(world.scenario, "claim:here", "person-stays", "about")
    await world.scenario.item("item:here", WORDS, person=STAYS)
    call = world.tools()[tool]
    world.grants.down = True
    refused = await call(**asked)
    assert refused["status"] == "unavailable"
    assert not refused.get("keys") and "said_by" not in refused
    world.grants.down = False
    assert (await call(**asked))["status"] in ("ok", "partial")


@pytest.mark.parametrize("waits", ["room", "transcript", "name"])
async def test_a_search_gives_up_on_an_answer_that_never_comes(world, monkeypatch, waits):
    """It holds a connection while it waits, so the wait has an end and gives it back."""
    pool = world.scenario.engine.sync_engine.pool
    held = []

    async def never(*_args, **_kwargs):
        held.append(pool.checkedout())
        await asyncio.Event().wait()

    monkeypatch.setattr(search_adapter, "RETRIEVAL_TIMEOUT_SECONDS", 0.2)
    if waits == "name":
        monkeypatch.setattr(world.access, "room_refs", never)
    else:
        world.grants.hang = never
    async with asyncio.timeout(10):
        if waits == "transcript":
            result = await world.tools()["transcript_search"](words=WORDS)
        else:
            result = await world.tools(WHOLE_UNIT if waits == "name" else None)["graph_search"](
                WORDS, person=STAYS)
    assert result["status"] == "unavailable", result
    assert held == [1] and pool.checkedout() == 0


@pytest.fixture
def engine(world):
    return wire.graph_query_engine(world.scenario.engine, world.access, _LINEAGE)


HERE = ReadingRoom("signal", ROOM, LiveRoom(frozenset({STAYS, LEAVES})))


async def test_who_may_see_is_not_determined_before_a_snapshot(engine):
    with pytest.raises(RetrievalUnavailableError, match="request_snapshot_unavailable"):
        await engine.determine(HERE, None)


@pytest.mark.parametrize("made_in", ["closed", "spent"])
async def test_an_answer_does_not_serve_a_newer_snapshot(world, engine, made_in):
    await world.say_beside()

    async def shown(held, key):
        async with engine.open_audience(
            HERE, frozenset(), GraphReadTime(NOW), _BUDGET, consume_request_snapshot=True,
            held=held,
        ) as read:
            return [row.graph_id for row in (await read.resolve_rows((key,))).values]

    async def refused_in_a_newer_one(held):
        await world.take_away()
        await world.say_beside("claim:beside-later")
        async with engine.request_snapshot():
            with pytest.raises(RetrievalUnavailableError, match="request_snapshot_unavailable"):
                await shown(held, "claim:beside-later")
            assert await shown(await engine.determine(HERE, None), "claim:beside-later") == []

    async with engine.request_snapshot():
        held = await engine.determine(HERE, None)
        assert await shown(held, "claim:beside") == ["claim:beside"]
        if made_in == "spent":
            await refused_in_a_newer_one(held)
    if made_in == "closed":
        await refused_in_a_newer_one(held)


async def test_an_answer_serves_only_the_room_and_instant_it_was_made_for(world, engine):
    here = HERE
    beside = replace(here, conversation_id=OTHER_ROOM)
    now, past = GraphReadTime(NOW), GraphReadTime(NOW, system_at=AT)

    async def opened(room, time, held):
        async with engine.open_audience(
            room, frozenset(), time, _BUDGET, consume_request_snapshot=True, held=held,
        ) as read:
            return read.unit

    async with engine.request_snapshot():
        held = await engine.determine(here, None)
        world.grants.asked = 0
        for room, time in ((beside, now), (here, past)):
            with pytest.raises(RetrievalUnavailableError, match="reading_authority_mismatch"):
                await opened(room, time, held)
        assert await opened(here, now, held) == UNIT
        with pytest.raises(RetrievalUnavailableError, match="request_snapshot_unavailable"):
            await opened(here, now, held)
    with pytest.raises(RetrievalUnavailableError, match="request_snapshot_unavailable"):
        await opened(here, now, held)
    assert world.grants.asked == 0


@pytest.mark.parametrize("backend", ["managed", "files"])
async def test_an_answer_serves_concerns_that_grew_as_a_new_one_would(world, backend):
    data = world.scenario
    if backend == "managed":
        reader, former = RetrievalAccess(world.access, _LINEAGE), None
    else:
        former = "generated-former"
        people = replace(data.persons, _subject_aliases={former: "fixture-other-member"})
        access = IdentityAccess.for_files(people, data.policy)
        reader = RetrievalAccess(access, LineagePolicy.from_policy(data.policy, access=access))
    here = ReadingRoom("signal", ROOM, LiveRoom(frozenset({STAYS})))
    grown = frozenset({"fixture-other-member"})
    held = ReaderAuthority(here, *await reader.authority(here, frozenset(), None), None)
    assert not grown & held.scope.audience
    rebuilt = reader.reuse(held, here, grown, None)
    assert rebuilt == await reader.authority(here, grown, None)
    assert grown <= rebuilt[1].audience
    assert former is None or former in rebuilt[1].audience
