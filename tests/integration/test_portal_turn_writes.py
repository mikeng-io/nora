"""What a person's message in the web app changes in the graph, on real Postgres through the real
door, the queue and a portal turn whose scripted model uses the real graph tools
(docs/design/web/threads.md «What a person can do»).

Ada speaks in the group, only views the hall, and is no part of the hidden room; Ben speaks in all
three. What each sees is read through the door too. Generated placeholders."""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.egress import LeakGuard
from nora.agent.lineage import LineagePolicy
from nora.app.api import build_public_door, public_operations, public_routes
from nora.app.bridge_obligations import enqueue_portal_turn
from nora.conversation import SqlOwedTurns, SqlPortalLines
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.identity import room_handle
from nora.domain.lineage import PORTAL, ROW, Lineage, LiveRoom, message
from nora.domain.managed import Identifier, room_scope_id
from nora.domain.models import NormalizedMessage
from nora.domain.ports import EngageDecision, EngagementRequest
from nora.engagement.graph_context import EngagementGraph
from nora.infra.sql.cognitive_graph_schema import EDGE, INTENTION
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.memory import wire as memory_wire
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import (
    AddEdge,
    CreateClaim,
    PassContext,
    Retire,
    Revise,
    Scope,
)
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import ReadingRoom
from nora.obs.metrics import Metrics
from nora.people import AuthorityService
from nora.policy import Conversation, Policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry, FakeTopologySource
from nora.testing.memory_index import FakeQueryEmbedder
from nora.testing.room_slots import FakeRoomSlots
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.builders import override_config
from tests.infra.test_graph_holdings import claim, intention
from tests.infra.test_retrieval_scope import Scenario
from tests.integration.portal_world import (
    GROUP,
    OTHER,
    PERSON,
    UNIT,
    Echo,
    Process,
    World,
    build_world,
    process,
)
from tests.integration.test_portal_reply import PATH
from tests.web.test_intake_operations_v1 import _person

pytestmark = pytest.mark.integration

TOKENS = {who: f"synthetic-write-token-{n}" for n, who in enumerate((PERSON, OTHER))}
HALL, HIDDEN = "fixture-hall", "fixture-hidden"
CHAT = str(uuid5(NAMESPACE_DNS, "portal.turn.writes.ada"))  # Ada's own Signal chat with Nora
MINE = f"{PORTAL}:{PERSON}"
SUPPER, LATER = "Book the quayside supper at seven", "Book the quayside supper at eight"
SOON = (datetime.now(UTC) + timedelta(days=2)).replace(microsecond=0)


def _policy() -> Policy:
    both = frozenset({PERSON, OTHER})
    rooms = tuple(Conversation("signal", frozenset({key}), people, primary_id=key, unit=UNIT)
                  for key, people in ((GROUP, both), (HALL, both), (HIDDEN, frozenset({OTHER})),
                                    (CHAT, frozenset({PERSON}))))
    return Policy(rooms, dm_persons=both, _primary=UNIT,
                  _by_id={("signal", room.primary_id): room for room in rooms})


async def _access(bindings: FakeBindingStore) -> tuple[IdentityAccess, FakeGrantStore]:
    def allow(who: str, action: Action, room: str) -> Statement:
        return Statement(Identity(who), action, ResourceAddress(
            ResourceKind.GROUP_ROOM, f"signal/{room}"), Effect.ALLOW, authored())

    topology = FakeTopologySource(
        rooms={room_scope_id("signal", key): (UNIT, False) for key in (GROUP, HALL, HIDDEN, CHAT)},
        units={UNIT: "home"}, workspaces={"home"}, primary_unit=UNIT)
    statements, grants = FakeStatementRecord(), FakeGrantStore()
    authority = AuthorityService(bindings, statements, grants, topology)
    await statements.change(operation_id="op-seed", add=(
        *(allow(OTHER, action, room) for action in (Action.VIEW, Action.SPEAK)
          for room in (GROUP, HALL, HIDDEN)),
        allow(PERSON, Action.VIEW, GROUP), allow(PERSON, Action.SPEAK, GROUP),
        allow(PERSON, Action.VIEW, HALL),
        *(Statement(Identity(who), Action.DIRECT, ResourceAddress(ResourceKind.UNIT, UNIT),
                    Effect.ALLOW, authored()) for who in (PERSON, OTHER))))
    await authority.publish()
    return IdentityAccess(bindings=bindings, authority=authority, topology=topology,
                          registry=FakeIdentityRegistry()), grants


class Acts(Echo):
    """Calls graph tools before it answers. Each step is a tool's name and its arguments, or a
    function of the graph id of the message the turn answers that gives them."""

    def __init__(self, *steps: tuple[str, dict[str, Any] | Callable[[str], dict[str, Any]]]):
        super().__init__(texts=("Fixture answer",))
        self.steps, self.answers, self.asked = steps, [], ""

    async def invoke(self, *, tools, **kwargs):
        by_name = {tool.tool_name: tool for tool in tools}
        for name, arguments in self.steps:
            given = arguments(self.asked) if callable(arguments) else arguments
            self.answers.append(await by_name[name](**given))
        return await super().invoke(tools=tools, **kwargs)


@dataclass
class Web:
    world: World
    client: Any
    scenario: Scenario
    access: IdentityAccess
    grants: FakeGrantStore
    lineage: LineagePolicy
    #: What else the process and the tool registry of each turn are given.
    more: dict[str, Any] = field(default_factory=dict)
    tools: dict[str, Any] = field(default_factory=dict)

    def nora(self, model: Echo) -> Process:
        """One Nora process whose passes read and write the real graph."""
        engine, reads = self.world.engine, (self.access, self.lineage)
        tools = memory_wire.graph_read_tools(engine, *reads, FakeQueryEmbedder(), None)
        return process(
            self.world, model, access=self.access,
            graph=EngagementGraph(
                self.access, memory_wire.message_graph_ids(engine, *reads),
                memory_wire.pass_assembler(engine, *reads, FakeQueryEmbedder(), None)),
            graph_tools={"graph_retrieval": tools, "engagement_graph_retrieval": tools,
                         "intention_admission": self.admission(), **self.tools}, **self.more)

    def admission(self) -> Any:
        return memory_wire.admission(
            self.world.engine, None, self.world.policy,
            LeakGuard(self.world.doctrine.get(applies_to="tag"), self.world.cfg.doctrine.canary),
            content_checks=False, access=self.access, room_slots=FakeRoomSlots({}))

    async def say(self, text: str, model: Acts) -> tuple[str, list[Any]]:
        """Ada writes in the web app and Nora takes the turn: her message's graph id, and what
        each tool call answered."""
        op_id = str(uuid4())
        resp = await self.client.post(
            PATH, data=json.dumps({"id": op_id, "kind": "message", "text": text}).encode(),
            headers={"Authorization": f"Bearer {TOKENS[PERSON]}",
                     "Content-Type": "application/json"})
        body = await resp.json()
        assert resp.status == 200 and body["outcome"] == "complete", body
        async with self.world.engine.connect() as conn:
            model.asked = str(await conn.scalar(sa.select(MESSAGES.c.graph_id).where(
                MESSAGES.c.platform_message_id == op_id)))
        nora = self.nora(model)
        try:
            assert await nora.run_next() is not None
        finally:
            await nora.close()
        assert nora.model.invocations == 1
        return model.asked, model.answers

    async def group_turn(self, model: Echo | None = None, said: str | None = None) -> str:
        """Ben asks Nora in the group; the prompt of that turn. `said` is his recorded message."""
        nora = self.nora(model or Echo())
        async with self.world.engine.connect() as conn:
            row_id = await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == said))
        try:
            await nora.runner._engagement.run(EngagementRequest(
                message=replace(NormalizedMessage(
                    "signal", GROUP, "group", OTHER, None, int(time.time() * 1000),
                    "Fixture what is planned?", {},
                    message_id="fixture-group-question"), admitted_unit=UNIT),
                decision=EngageDecision(engage=True, reason="trigger_text"), tag_id="fixture-tag",
                message_row_id=row_id))
        finally:
            await nora.close()
        return str(nora.model.shown[0]["prompt"])

    async def read(self, path: str, who: str) -> dict[str, Any]:
        resp = await self.client.get(
            f"/v1/graph/{path}", headers={"Authorization": f"Bearer {TOKENS[who]}"})
        body = await resp.json()
        assert resp.status == 200, body
        return dict(body)

    async def seen(self, who: str, key: str) -> tuple[dict[str, Any], str]:
        """The one thread this person has, opened, and everything the door tells them of it: the
        list, the thread, and the matter `key` among what Nora holds, listed and opened."""
        listed = await self.read(f"threads?unit={UNIT}", who)
        thread, = listed["payload"]["items"]
        opened = await self.read(f"threads/{thread['id']}", who)
        told = (listed, opened, await self.read(f"holdings?unit={UNIT}", who),
                await self.read(f"holdings/{key}", who))
        return opened["payload"], json.dumps(told, ensure_ascii=False)

    async def matters(self) -> dict[str, dict[str, Any]]:
        async with self.world.engine.connect() as conn:
            return {row["id"]: dict(row) for row in (
                await conn.execute(sa.select(INTENTION))).mappings()}

    async def cited(self, source: str) -> set[str]:
        async with self.world.engine.connect() as conn:
            return set(await conn.scalars(sa.select(EDGE.c.dst_id).where(
                EDGE.c.src_id == source, EDGE.c.type == "cites")))

    async def shown_in(self, room: str, *ids: str) -> set[str]:
        """Which of these rows a pass in the group room `room` may be shown."""
        live = LiveRoom(frozenset({PERSON, OTHER}))
        async with memory_wire.graph_query_engine(
            self.world.engine, self.access, self.lineage,
        ).open_audience(
            ReadingRoom("signal", room, live, expected_unit=UNIT), frozenset(),
            GraphReadTime(datetime.now(UTC)), GraphReadBudget(20, 20, 1, 1, 20, 12),
        ) as read:
            return {row.graph_id for row in (await read.resolve_rows(ids)).values}


@pytest.fixture
async def web(clean_pg_url, tmp_path, monkeypatch, aiohttp_client) -> AsyncIterator[Web]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    world = await build_world(clean_pg_url, tmp_path)
    world.policy = _policy()
    bindings, sessions, metrics = FakeBindingStore(), FakeSessionAuthority(), Metrics()
    for who, token in TOKENS.items():
        await _person(bindings, sessions, who, token)
    await bindings.bind_identifiers(
        account_id=f"acct-{PERSON}", identifiers=frozenset({Identifier("signal", "uuid", CHAT)}))
    access, grants = await _access(bindings)
    lineage = LineagePolicy.from_policy(world.policy, access=access)
    transcript = SqlTranscriptHistory(world.engine)

    async def owe_turn(conn: Any, said: Any, row_id: int) -> None:
        await enqueue_portal_turn(conn, said, row_id, store=world.bridge)

    app = build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions, screen=lambda _: None,
                             direct_access=access, primary_unit=lambda: UNIT,
                             transcript=transcript, owed_turns=SqlOwedTurns(world.engine),
                             topology=access._topology, authority=access._authority,
                             thread_graph=lambda viewer: memory_wire.graph_query_engine(
                                 world.engine, access, lineage, viewer_access=viewer)),
        operations=public_operations(
            portal_lines=SqlPortalLines(records=world.record_store(), owe_turn=owe_turn),
            direct_access=access, primary_unit=lambda: UNIT, portal_answered=True,
            transcript=transcript, screen=lambda _: None),
        metrics=metrics, bindings=bindings, sessions=sessions)
    built = Web(world, await aiohttp_client(app), Scenario(
        world.engine, world.persons, world.policy), access, grants, lineage)
    for room in (GROUP, HALL, HIDDEN):  # what a room is comes from its recorded lines
        await built.scenario.item(
            f"line:{room}", "Hello", unit=UNIT, room=room, person=OTHER, delivery_status="sent",
            at=datetime.now(UTC) - timedelta(hours=2), origin_room=f"signal:{room}",
            exposure="external", lineage=_from(room))
    try:
        yield built
    finally:
        await world.engine.dispose()


def _from(room: str) -> Any:
    return Lineage.of({ROW: (message(f"signal:{room}"),)}).to_json()


async def _matter(web: Web, room: str, key: str = "intention:supper", **fields: Any) -> str:
    """An open matter of the group room `room`, as a pass of that room would have written it."""
    return await intention(web.scenario, key, **{
        "unit": UNIT, "room": room, "identities": [PERSON], "owed_to": PERSON, "content": SUPPER,
        "lineage": _from(room), **fields})


def _operation(op: str, content: str, **fields: Any) -> dict[str, Any]:
    return {"op": op, "form": "achieve", "content": content, "owner": "nora", "owed_to": PERSON,
            "condition": {"form": "untyped", "value": "The table is booked"},
            "deadline": SOON.isoformat(), "delivery": "when_it_comes_up", **fields}


def _read(key: str) -> tuple[str, dict[str, Any]]:
    return "graph_read", {"id": key}


def _commit(op: str, content: str = LATER, *, cite: bool = True, **fields: Any) -> tuple[str, Any]:
    """One committed operation, citing the message the turn answers unless told not to."""
    def given(asked: str) -> dict[str, Any]:
        cited = {"citations": [asked]} if cite else {}
        if op == "close":
            return {"operations": [{"op": op, "closing_evidence": asked, **fields}]}
        if op == "drop":
            return {"operations": [{"op": op, **cited, **fields}]}
        return {"operations": [_operation(op, content, **cited, **fields)]}
    return "graph_commit", given


def _cites(key: str, *also: str, content: str = LATER) -> tuple[str, Any]:
    """A revision of `key` that cites the message the turn answers and `also`."""
    return "graph_commit", lambda asked: {"operations": [
        _operation("revise", content, base=key, citations=[asked, *also])]}


def _refusal(answer: dict[str, Any]) -> tuple[str, str]:
    entry, = answer["operations"]
    assert entry["status"] == "refused", entry
    return entry["reason"], entry["note"]


async def test_move_it_revises_ones_own_matter_and_cites_that_message(web):
    _, (opened,) = await web.say("Fixture book the supper", Acts(_commit("open", SUPPER)))
    own = opened["operations"][0]["id"]

    asked, answers = await web.say("Fixture move it an hour", Acts(
        _read(own), _commit("revise", base=own)))

    assert answers[-1]["status"] == "ok", answers
    revised = answers[-1]["operations"][0]["id"]
    matters = await web.matters()
    assert (matters[revised]["content"], matters[revised]["replaces"]) == (LATER, own)
    assert matters[own]["state"] == "superseded"
    assert await web.cited(revised) == {asked}
    assert {row["origin_room"] for row in matters.values()} == {MINE}
    assert await web.shown_in(GROUP, own, revised) == set()


@pytest.mark.parametrize("op", ["revise", "drop", "close"])
async def test_somebody_who_may_only_view_the_room_changes_nothing_and_nora_can_say_why(web, op):
    key = await _matter(web, HALL)
    before = await web.matters()

    _, (read, answer) = await web.say("Fixture move it an hour", Acts(
        _read(key), _commit(op, base=key)))

    assert SUPPER in read
    reason, note = _refusal(answer)
    assert reason == "not_a_speaker" and "not speak in the room" in note
    assert await web.matters() == before


async def test_a_right_to_speak_that_cannot_be_asked_changes_nothing(web):
    key = await _matter(web, GROUP)
    before = await web.matters()

    def outage(asked: str) -> dict[str, Any]:
        web.grants.down = True
        return _commit("revise", base=key)[1](asked)

    _, answers = await web.say("Fixture move it an hour", Acts(
        _read(key), ("graph_commit", outage)))

    assert answers[-1]["status"] == "unavailable"
    assert await web.matters() == before


@pytest.mark.parametrize("fields", [{"room": HIDDEN}, {"room": GROUP, "unit": "fixture-affiliate"}])
async def test_a_matter_out_of_the_persons_reach_reads_as_one_that_does_not_exist(web, fields):
    key = await _matter(web, **fields)
    before = await web.matters()

    _, (read, answer, missing_read, missing) = await web.say("Fixture move it an hour", Acts(
        _read(key), _commit("revise", base=key),
        _read("intention:none"), _commit("revise", base="intention:none")))

    # The range that was searched ends now, and the minute may change between the two reads.
    searched = re.compile(r"\S+T\d\d:\d\d\S* to \S+T\d\d:\d\d\S*")
    assert len(searched.findall(str(read))) == 1
    assert SUPPER not in str(read)
    assert searched.sub("", str(read)) == searched.sub("", str(missing_read))
    assert _refusal(answer) == _refusal(missing)
    assert await web.matters() == before


async def test_a_groups_matter_changed_in_the_web_app_stays_there_and_tells_only_who(web):
    key = await _matter(web, GROUP)

    asked, answers = await web.say("Fixture move it, my sister is ill", Acts(
        _read(key), _commit("revise", base=key)))

    assert answers[-1]["status"] == "ok", answers
    revised = answers[-1]["operations"][0]["id"]
    row, before = (matters := await web.matters())[revised], matters[key]
    for kept in ("origin_room", "exposure", "lineage"):
        assert row[kept] == before[kept]
    assert await web.cited(revised) == {asked}
    assert await web.shown_in(GROUP, revised, asked) == {revised}

    thread, told = await web.seen(OTHER, revised)
    assert (thread["text"], thread["changed_by"]["id"]) == (LATER, PERSON)
    assert thread["asserted_at"] is not None and thread["rests_on"] == []
    prompt = await web.group_turn()
    assert LATER in prompt
    for text in (told, prompt):
        assert "sister" not in text and asked not in text and PORTAL not in text


async def test_who_asked_still_sees_the_change_and_what_they_asked_it_with(web):
    key = await _matter(web, GROUP)
    asked, answers = await web.say("Fixture move it", Acts(
        _read(key), _commit("revise", base=key)))
    revised = answers[-1]["operations"][0]["id"]

    thread, told = await web.seen(PERSON, revised)
    _, (read,) = await web.say("Fixture why?", Acts(_read(revised)))

    assert (thread["text"], thread["changed_by"]["id"]) == (LATER, PERSON)
    assert asked in told
    assert LATER in read and "Fixture move it" in read


async def test_a_groups_matter_dropped_in_the_web_app_ends_there_for_everybody(web):
    key = await _matter(web, GROUP)
    before = (await web.read(f"threads?unit={UNIT}", OTHER))["payload"]["items"]

    asked, answers = await web.say("Fixture drop it", Acts(_read(key), _commit("drop", base=key)))

    assert answers[-1]["status"] == "ok", answers
    assert (await web.read(f"threads?unit={UNIT}", OTHER))["payload"]["items"] == []
    settled = (await web.read(f"threads/{before[0]['id']}", OTHER))["payload"]
    assert (settled["state"], settled["ending"], settled["changed_by"]["id"]) == (
        "settled", "dropped", PERSON)
    assert asked not in json.dumps(settled)


async def test_a_groups_reminder_is_moved_from_the_web_app_and_stays_the_groups(web):
    def at(hour: int) -> dict[str, Any]:
        return {"kind": "time", "at": SOON.replace(hour=hour).isoformat(), "zone": "UTC"}

    key = await _matter(web, GROUP, delivery_mode="choose_moment", trigger=at(10))

    _, answers = await web.say("Fixture move it an hour", Acts(_read(key), _commit(
        "revise", base=key, delivery="choose_moment", trigger=at(11))))

    assert answers[-1]["status"] == "ok", answers
    row = (await web.matters())[answers[-1]["operations"][0]["id"]]
    assert row["origin_room"] == f"signal:{GROUP}"
    assert datetime.fromisoformat(row["trigger"]["at"]).hour == 11


PRIVATE = "the fixture clinic wants to see my sister again before the weekend"


@pytest.mark.parametrize("seen_in", ["graph rows", "transcript", "transcript_read"])
async def test_words_said_in_private_are_refused_in_the_groups_matter(web, seen_in):
    key = await _matter(web, GROUP)
    # A graph row shows the beginning of what was said, a transcript the whole of it.
    much = "" if seen_in == "graph rows" else "多" * 2_000
    await web.say(f"Fixture hello, {much}{PRIVATE}", Acts())
    if seen_in == "transcript_read":  # the prompt shows this turn's own line alone
        web.world.cfg = override_config(web.world.cfg, {
            "store.context_window": 1, "store.prompt_window": 1})
    before = await web.matters()
    again = (("transcript_read", {"limit": 60}),) if seen_in == "transcript_read" else ()

    _, answers = await web.say("Fixture move it an hour", Acts(*again, _read(key), _commit(
        "revise", f"{LATER}, because {PRIVATE}", base=key)))

    reason, note = _refusal(answers[-1])
    assert reason == "private_words" and "stays as it was" in note
    assert await web.matters() == before
    assert "clinic" not in await web.group_turn()


async def test_what_nora_said_herself_in_private_is_refused_too(web):
    key = await _matter(web, GROUP)
    acts = Acts()
    acts.texts = (f"Fixture hello, {'多' * 2_000}{PRIVATE}",)
    await web.say("Fixture hello", acts)
    await web.say("Fixture thanks", Acts())  # so it is not the line the request answers

    _, answers = await web.say("Fixture move it an hour", Acts(
        _read(key), _commit("revise", f"{LATER}, because {PRIVATE}", base=key)))

    assert _refusal(answers[-1])[0] == "private_words"


async def test_a_wording_nora_proposed_goes_through_once_the_person_says_yes(web):
    key = await _matter(web, GROUP)
    wording = "Book the quayside supper at eight, six people, a table on the terrace"
    await web.say(f"Fixture hello, {PRIVATE}", Acts())
    proposes = Acts()
    proposes.texts = (f"Shall I make it: {wording}?",)
    await web.say("Fixture move it an hour", proposes)
    before = await web.matters()

    _, (_, further_back, agreed) = await web.say("Fixture yes", Acts(
        _read(key), _commit("revise", f"{wording}, {PRIVATE}", base=key),
        _commit("revise", wording, base=key)))

    assert _refusal(further_back)[0] == "private_words"
    assert agreed["status"] == "ok", agreed
    matters = await web.matters()
    changed, = matters.keys() - before.keys()
    assert matters[changed]["content"] == wording
    assert await web.shown_in(GROUP, changed) == {changed}


OWN = "The harbour master has answered about the mooring for the evening"


@pytest.mark.parametrize("fields", [
    {"condition": {"form": "untyped", "value": OWN}},
    {"drop_when": {"form": "untyped", "value": OWN}},
    {"delivery": "choose_moment", "trigger": {
        "kind": "condition", "form": "identity_event", "value": {
            "identity_id": OTHER, "platform": "signal", "room": GROUP, "text": OWN}}}])
async def test_a_matter_keeps_its_own_long_words_in_every_part(web, fields):
    """Nora reads them with the matter, so they are among what she was shown."""
    key = await _matter(web, GROUP)
    _, answers = await web.say(f"Fixture add: {OWN}", Acts(
        _read(key), _commit("revise", SUPPER, base=key, **fields)))
    held = answers[-1]["operations"][0]["id"]

    _, (read, answer) = await web.say("Fixture move it an hour", Acts(
        _read(held), _commit("revise", base=held, **fields)))

    assert OWN in read and answer["status"] == "ok", answer


async def test_a_refusal_for_another_reason_does_not_speak_of_citations(web):
    key = await _matter(web, GROUP)

    _, answers = await web.say("Fixture tell us when I am home", Acts(_read(key), _commit(
        "revise", base=key, delivery="choose_moment", trigger={
            "kind": "condition", "form": "item_match", "value": {
                "family": "presence", "about": PERSON, "kind": "stay_began"}})))

    reason, note = _refusal(answers[-1])
    assert reason == "scope_widening" and "location on" in note and "Cite only" not in note


async def test_words_of_another_group_are_refused_in_the_groups_matter(web):
    key = await _matter(web, GROUP)
    await claim(web.scenario, "claim:hall", unit=UNIT, room=HALL, part="fact",
                content={"text": PRIVATE}, lineage=_from(HALL))

    _, (read, _, answer) = await web.say("Fixture move it an hour", Acts(
        _read("claim:hall"), _read(key),
        _commit("revise", f"{LATER}, because {PRIVATE}", base=key)))

    assert PRIVATE in read
    assert _refusal(answer)[0] == "private_words"


@pytest.mark.parametrize("fields", [
    {"condition": {"form": "untyped", "value": PRIVATE}},
    {"drop_when": {"form": "untyped", "value": PRIVATE}},
    {"delivery": "choose_moment", "trigger": {
        "kind": "condition", "form": "identity_event", "value": {
            "identity_id": OTHER, "platform": "signal", "room": GROUP, "text": PRIVATE}}}])
async def test_private_words_are_refused_in_every_part_of_the_matter(web, fields):
    key = await _matter(web, GROUP)
    await web.say(f"Fixture hello, {PRIVATE}", Acts())

    _, answers = await web.say("Fixture move it an hour", Acts(
        _read(key), _commit("revise", base=key, **fields)))

    assert _refusal(answers[-1])[0] == "private_words"
    entry, = answers[-1]["operations"]
    assert entry["field"].split(".")[0] in fields


@pytest.mark.parametrize(("cites", "named"), [("line:ada", None), ("line:ben", OTHER)])
async def test_a_group_turn_names_who_called_it_and_nobody_else_it_cites(web, cites, named):
    """Ben calls Nora in the group; Ada, who spoke before him, asked for nothing."""
    key = await _matter(web, GROUP)
    for line, person, ago in (("line:ada", PERSON, 5), ("line:ben", OTHER, 0)):
        await web.scenario.item(line, f"I am {line}", unit=UNIT, room=GROUP, person=person,
                                delivery_status="sent", exposure="external",
                                at=datetime.now(UTC) - timedelta(minutes=ago),
                                origin_room=f"signal:{GROUP}", lineage=_from(GROUP))
    nora = Acts(_read(key), _read(cites), ("graph_commit", {"operations": [
        _operation("revise", LATER, base=key, citations=[cites])]}))

    await web.group_turn(nora, said="line:ben")

    assert nora.answers[-1]["status"] == "ok", nora.answers
    thread, _ = await web.seen(PERSON, nora.answers[-1]["operations"][0]["id"])
    who = thread["changed_by"] and thread["changed_by"]["id"]
    assert (thread["text"], who) == (LATER, named)


async def test_in_a_long_chat_nora_is_told_which_message_to_cite(web):
    """The prompt shows a long exchange shortened, without the ids of its messages."""
    key = await _matter(web, GROUP)
    await web.say("Fixture hello, " + "多" * 2_000, Acts())

    asked, (_, uncited, cited) = await web.say("Fixture move it an hour", Acts(
        _read(key), _commit("revise", base=key, cite=False), _commit("revise", base=key)))

    reason, note = _refusal(uncited)
    handle = note.removeprefix("Cite the message that asks for this: ").removesuffix(".")
    assert reason == "missing_evidence" and handle in asked
    assert cited["status"] == "ok", cited


async def test_the_askers_own_words_in_the_request_may_stand_in_the_matter(web):
    key = await _matter(web, GROUP)
    asked = "Book the quayside supper at eight for six people on the terrace"

    _, answers = await web.say(f"Fixture change it: {asked}", Acts(
        _read(key), _commit("revise", asked, base=key)))

    assert answers[-1]["status"] == "ok", answers


async def test_a_request_said_in_two_messages_may_cite_both(web):
    key = await _matter(web, GROUP)
    earlier, _ = await web.say("Fixture move the supper", Acts())

    asked, answers = await web.say("Fixture to eight", Acts(
        _read(key), _read(earlier), _cites(key, earlier)))

    assert answers[-1]["status"] == "ok", answers
    revised = answers[-1]["operations"][0]["id"]
    assert await web.cited(revised) == {asked, earlier}
    assert await web.shown_in(GROUP, revised, asked, earlier) == {revised}


async def test_a_matter_is_moved_again_in_the_same_chat(web):
    """The chat holds the first request, the old wording and Nora's answer that repeats it."""
    whole = SUPPER + " for six people on the terrace by the water"
    key = await _matter(web, GROUP, content=whole)
    acts = Acts(_read(key), _commit("revise", whole.replace("seven", "eight"), base=key))
    acts.texts = (f"Fixture done: {whole.replace('seven', 'eight')}",)
    first, answers = await web.say("Fixture move it an hour", acts)
    moved = answers[-1]["operations"][0]["id"]

    _, answers = await web.say("Fixture move it again", Acts(
        ("transcript_read", {"limit": 60}), _read(moved), _read(first),
        _cites(moved, first, content=whole.replace("seven", "nine"))))

    assert answers[-1]["status"] == "ok", answers
    row = (await web.matters())[answers[-1]["operations"][0]["id"]]
    assert "at nine for six" in row["content"] and row["origin_room"] == f"signal:{GROUP}"


async def test_what_nora_said_in_the_private_chat_is_no_ground_and_she_is_told_what_is(web):
    key = await _matter(web, GROUP)
    await web.say("Fixture hello", Acts())
    async with web.world.engine.connect() as conn:
        hers = str(await conn.scalar(sa.select(MESSAGES.c.graph_id).where(
            MESSAGES.c.platform == PORTAL, MESSAGES.c.is_nora == 1)))
    before = await web.matters()

    asked, answers = await web.say("Fixture move it an hour", Acts(
        _read(key), _read(hers), _cites(key, hers)))

    reason, note = _refusal(answers[-1])
    assert reason == "scope_widening" and note.startswith("Cite only ")
    assert note.removeprefix("Cite only ").split(",")[0] in asked
    assert await web.matters() == before


async def test_a_record_of_another_room_is_no_ground_for_a_groups_matter(web):
    """It would narrow who sees the matter: a room's own matter keeps its audience."""
    key = await _matter(web, GROUP)
    before = await web.matters()

    _, answers = await web.say("Fixture move it an hour", Acts(
        _read(key), _read(f"line:{HALL}"), _cites(key, f"line:{HALL}")))

    assert _refusal(answers[-1])[0] == "scope_widening"
    assert await web.matters() == before


@pytest.mark.parametrize("fields", [
    {"room": CHAT, "lineage": {}},
    {"room": None, "lineage": {}}])
async def test_a_matter_of_no_group_is_refused_with_where_to_ask(web, fields):
    """One begun in the person's own Signal chat, and one that belongs to no room."""
    if fields["room"]:
        await web.scenario.item("line:own", "Hello", unit=UNIT, room=CHAT, dm=True,
                                person=PERSON, origin_room=f"signal:{CHAT}",
                                at=datetime.now(UTC) - timedelta(hours=2),
                                exposure="external", lineage=fields["lineage"])
    key = await _matter(web, **fields)
    before = await web.matters()

    _, (read, answer) = await web.say("Fixture move it an hour", Acts(
        _read(key), _commit("revise", base=key)))

    assert SUPPER in read
    reason, note = _refusal(answer)
    assert reason == "scope_widening" and "ask in the chat where it began" in note
    assert await web.matters() == before


def _wake() -> PassContext:
    """The reflection over Ada's portal room, which nobody asked for."""
    return PassContext(UNIT, MINE, True, "wake", "reflection", "fixture-wake", "", "", "", "",
                       "", "", "", "")


async def test_reflection_over_the_private_chat_changes_nothing_in_the_group(web):
    """Nobody asked: what Nora concludes there by herself stays there."""
    key = await _matter(web, GROUP)
    said, _ = await web.say("Fixture I would rather eat late", Acts())
    before = await web.matters()
    raw = _operation("revise", LATER, base=key, citations=[said])
    proposal = parse_intention_operation(raw, _wake())
    assert not isinstance(proposal, Refusal)

    result = await web.admission().admit((proposal,), _wake(), {key, said})

    assert result.outcomes == (Refusal("scope_widening", "base"),)
    assert await web.matters() == before


@pytest.mark.parametrize("asked", [False, True])
async def test_a_group_keeps_its_fact_when_somebody_corrects_it_in_private(web, asked):
    """Neither a reflection nor the turn itself changes it: a request changes matters alone."""
    fact = await claim(web.scenario, "claim:table", unit=UNIT, room=GROUP, part="fact",
                       lineage=_from(GROUP))
    said, _ = await web.say("Fixture no, the table is for eight", Acts())
    mine = CreateClaim(
        id="claim:mine", basis="inferred", reasoning="told", confidence="high",
        scope=Scope(UNIT, exposure=None), citations=(said,), content={"text": "For eight"})
    retired = Retire(id="claim:gone", basis="inferred", reasoning="told", confidence="high",
                     scope=Scope(UNIT, exposure=None), citations=(said,), base=fact)

    context = replace(_wake(), occasion="called", asked=said) if asked else _wake()
    result = await web.admission().admit(
        (Revise(base=fact, replacement=replace(mine, id="claim:new")), retired, mine),
        context, {fact, said})

    refused = Refusal("scope_widening", "base")
    assert result.outcomes[:2] == (refused, refused)
    if not asked:  # a wake may keep what it concludes, in the private room
        assert getattr(result.outcomes[2], "id", None) == "claim:mine", result.outcomes
    assert await web.shown_in(GROUP, fact, "claim:mine") == {fact}


async def test_reflection_over_the_private_chat_links_nothing_to_a_groups_claim(web):
    fact = await claim(web.scenario, "claim:table", unit=UNIT, room=GROUP, part="fact",
                       lineage=_from(GROUP))
    said, _ = await web.say("Fixture the table is for eight", Acts())
    link = AddEdge(id="edge:mine", basis="inferred", reasoning="deduced", confidence="high",
                   scope=Scope(UNIT, exposure=None), citations=(said,), type="cites",
                   source=fact, target=said)

    result = await web.admission().admit((link,), _wake(), {fact, said})

    assert result.outcomes == (Refusal("scope_widening", "base"),)
    assert await web.cited(fact) == set()


@pytest.mark.parametrize(("cite", "reason"), [
    (False, "missing_evidence"), (True, "scope_widening")])
async def test_nothing_is_scheduled_for_a_group_from_the_web_app(web, cite, reason):
    group = room_handle(f"signal:{GROUP}")

    _, (answer,) = await web.say("Fixture tell them at noon", Acts(_commit(
        "open", "Tell them the secret", cite=cite, rooms=[group], delivery="choose_moment",
        trigger={"kind": "time", "at": SOON.isoformat()})))

    assert _refusal(answer)[0] == reason
    assert await web.matters() == {}


async def test_a_groups_matter_is_not_reworded_without_citing_who_asked(web):
    key = await _matter(web, GROUP)
    before = await web.matters()

    _, answers = await web.say("Fixture move it an hour", Acts(
        _read(key), _commit("revise", "The secret of the web app", cite=False, base=key)))

    assert _refusal(answers[-1])[0] == "missing_evidence"
    assert await web.matters() == before


async def test_a_delivery_for_later_is_refused_while_nothing_can_bring_it_to_the_web_app(web):
    _, (answer,) = await web.say("Fixture remind me", Acts(_commit(
        "open", "Remind them", delivery="choose_moment",
        trigger={"kind": "time", "at": SOON.isoformat()})))

    reason, note = _refusal(answer)
    assert reason == "no_later_delivery" and "later time" in note
    assert await web.matters() == {}
