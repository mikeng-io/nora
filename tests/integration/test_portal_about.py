"""A portal message that says what it was asked about, on real Postgres through the real door and a
real portal turn with a scripted model (docs/design/web/chat.md «Asking about what is on screen»).

Ada and Ben both view the group room; only Ben views the hidden one; each holds a direct room, and
an affiliate unit has a room both view. Every claim is about what Ada's message brings her.
Generated placeholders."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any, NamedTuple
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.prefill import engagement_floor
from nora.agent.room import Room
from nora.app.api import build_public_door, public_operations, public_routes
from nora.app.bridge_obligations import enqueue_portal_turn
from nora.app.composition_asked_about import turn_reads
from nora.conversation import SqlOwedTurns, SqlPortalLines
from nora.documents.app.asked_about import AskedAboutDocuments
from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.asked_about import AboutReads, AboutReference, AskedAbout
from nora.domain.documents import RevisionIn
from nora.domain.framing import TAG_HEADER
from nora.domain.identity import Identifier
from nora.domain.lineage import PORTAL, ROW, Lineage, message
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.engagement.graph_context import EngagementGraph
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, FORGET_REQUEST, REGISTRY
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema import BRIDGE_WORK, MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.location.domain.saved_places import PlaceAsk
from nora.location.wire import door_places, positions_store
from nora.memory import wire as memory_wire
from nora.memory.app.holdings import HOLDING_BUDGET
from nora.memory.domain.threads import thread_address
from nora.memory.wire import graph_query_engine
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, named_viewable_rooms
from nora.people.wire import door_people
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry, FakeTopologySource
from nora.testing.memory_index import FakeQueryEmbedder
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.infra.test_graph_holdings import claim, intention
from tests.infra.test_retrieval_scope import Scenario
from tests.integration.portal_world import (
    GROUP,
    OTHER,
    PERSON,
    UNIT,
    Echo,
    World,
    build_world,
    leaks,
    process,
)
from tests.integration.test_portal_reply import PATH, pass_inputs
from tests.web.test_intake_operations_v1 import _session

pytestmark = pytest.mark.integration

TOKENS = {who: f"synthetic-about-token-{n}" for n, who in enumerate((PERSON, OTHER))}
HIDDEN, AWAY, AFFILIATE = "fixture-hidden", "fixture-away", "fixture-affiliate"
OPEN = "fixture-open"  # a room of the unit that anybody may view
DM = {who: str(uuid5(NAMESPACE_DNS, f"about.{who}")) for who in (PERSON, OTHER)}
SAID = "Quayside supper on Friday"
GONE, UNREAD = "gone or cannot be shown", "could not be read"
UNAVAILABLE = '<asked_about kind="{}" status="unavailable"'


def _policy() -> Policy:
    both = frozenset({PERSON, OTHER})
    rooms = tuple(
        Conversation("signal", frozenset({key}), people, primary_id=key, unit=unit)
        for key, people, unit in (
            (GROUP, both, UNIT), (HIDDEN, frozenset({OTHER}), UNIT), (AWAY, both, AFFILIATE),
            (OPEN, both, UNIT),
            (DM[PERSON], frozenset({PERSON}), UNIT), (DM[OTHER], frozenset({OTHER}), UNIT)))
    return Policy(rooms, dm_persons=both, _primary=UNIT,
                  _by_id={("signal", room.primary_id): room for room in rooms})


class Reads(NamedTuple):
    access: IdentityAccess
    lineage: LineagePolicy


@dataclass
class About:
    """The door, the turn's reader and what they stand on."""

    world: World
    client: Any
    scenario: Scenario
    documents: SqlDocumentStore
    topology: FakeTopologySource
    reader: Any
    reads: Reads
    listed: Any
    places: Any

    async def send(self, about: Any = None, *, op_id: str | None = None,
                   text: str = "Fixture why?") -> tuple[int, dict[str, Any]]:
        body: dict[str, Any] = {"id": op_id or str(uuid4()), "kind": "message", "text": text}
        if about is not None:
            body["about"] = about
        resp = await self.client.post(PATH, data=json.dumps(body).encode(), headers={
            "Authorization": f"Bearer {TOKENS[PERSON]}", "Content-Type": "application/json"})
        return resp.status, dict(await resp.json())

    async def page(self) -> dict[str, Any]:
        resp = await self.client.get("/v1/graph/messages?room=portal", headers={
            "Authorization": f"Bearer {TOKENS[PERSON]}"})
        body = await resp.json()
        assert resp.status == 200, body
        return dict(body)

    async def name(self) -> str | None:
        """What Ada's one line says it was asked about is called."""
        mine, = [m for m in (await self.page())["payload"]["items"] if m["author"] == "person"]
        return mine["about"]["name"]

    async def prompt(self, reader: Any = None) -> str:
        """Run the one owed turn; the prompt it was shown."""
        nora = process(self.world, Echo(), asked_about=reader or self.reader)
        try:
            assert await nora.run_next() is not None
        finally:
            await nora.close()
        return str(nora.model.shown[0]["prompt"])

    async def said(self, key: str, body: str, *, room: str = GROUP, unit: str = UNIT,
                   person: str = OTHER) -> str:
        await self.scenario.item(
            key, body, unit=unit, room=room, person=person, dm=room in DM.values(),
            at=datetime.now(UTC) - timedelta(hours=1), origin_room=f"signal:{room}",
            exposure="external", delivery_status="sent", lineage=_from(room))
        return key

    async def member(self, who: str, room: str, name: str) -> None:
        """`who`, called `name`, is on the member list of `room`, where each kind is read from."""
        for store in self.listed:
            if await store.person(who) is None:
                await store.register(
                    person=ManagedPerson(who, PersonLifecycle.ACTIVE, display_name=name),
                    account=ManagedAccount(str(uuid4()), who, "signal", frozenset(
                        {Identifier("signal", "uuid", str(uuid4()))}), AccountState.BOUND))
            await store.set_membership(
                person_id=who, scope=Scope(ScopeKind.ROOM, room_scope_id("signal", room)),
                member=True, source="authored")

    async def place(self, name: str, unit: str) -> str:
        saved = await self.places.operations.apply(PERSON, PlaceAsk(
            id=str(uuid4()), kind="save_place", unit=unit, name=name, lat=22.31, lng=114.17))
        assert saved.payload.subject is not None, saved
        return str(saved.payload.subject)

    async def document(self, title: str, *, platform: str, room: str) -> str:
        key = uuid4()
        await self.documents.create(
            document_id=key, platform=platform, conversation_id=room, created_by=PERSON,
            revision=RevisionIn(title, {}, title, "a" * 64, (), PERSON))
        return str(key)


async def _authority(bindings: FakeBindingStore) -> tuple[AuthorityService, FakeTopologySource]:
    def scope(room: str) -> str:
        return room_scope_id("signal", room)

    def allow(who: Any, action: Action, kind: ResourceKind, key: str) -> Statement:
        return Statement(
            who if who is ANYONE else Identity(who), action, ResourceAddress(kind, key),
            Effect.ALLOW, authored())

    topology = FakeTopologySource(
        rooms={scope(GROUP): (UNIT, False), scope(HIDDEN): (UNIT, False),
               scope(AWAY): (AFFILIATE, False), scope(OPEN): (UNIT, True)},
        units={UNIT: "home", AFFILIATE: "home"}, workspaces={"home"}, primary_unit=UNIT)
    statements = FakeStatementRecord()
    authority = AuthorityService(bindings, statements, FakeGrantStore(), topology)
    room = ResourceKind.GROUP_ROOM
    await statements.change(operation_id="op-seed", add=(
        *(allow(who, Action.VIEW, room, f"signal/{key}")
          for who in (PERSON, OTHER) for key in (GROUP, AWAY)),
        allow(OTHER, Action.VIEW, room, f"signal/{HIDDEN}"),
        allow(ANYONE, Action.VIEW, room, f"signal/{OPEN}"),
        *(allow(who, Action.DIRECT, ResourceKind.UNIT, UNIT) for who in (PERSON, OTHER))))
    await authority.publish()
    return authority, topology


@pytest.fixture
async def world(clean_pg_url, tmp_path, monkeypatch) -> AsyncIterator[World]:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    built = await build_world(clean_pg_url, tmp_path)
    built.policy = _policy()
    built.persons = Persons(dict(built.persons.by_person),
                            {("signal", DM[who]): who for who in DM})
    try:
        yield built
    finally:
        await built.engine.dispose()


@pytest.fixture
async def about(world, aiohttp_client) -> About:
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    for who, token in TOKENS.items():
        await bindings.register(
            person=ManagedPerson(who, PersonLifecycle.ACTIVE, display_name=who),
            account=ManagedAccount(f"account-{who}", who, "signal", frozenset(
                {Identifier("signal", "uuid", DM[who])}), AccountState.BOUND))
        sessions.mint(token, _session(who, f"sess-{who}", datetime.now(UTC)))
    authority, topology = await _authority(bindings)
    access = IdentityAccess(bindings=bindings, authority=authority, topology=topology,
                            registry=FakeIdentityRegistry())
    lineage = LineagePolicy.from_policy(world.policy, access=access)
    documents, transcript = SqlDocumentStore(world.engine), SqlTranscriptHistory(world.engine)
    metrics = Metrics()
    world.metrics.append(metrics)

    async def owe_turn(conn: Any, message: Any, row_id: int) -> None:
        world.operations.append(message.message_id)
        await enqueue_portal_turn(conn, message, row_id, store=world.bridge)

    screen = lambda text: "held" if "Screened" in text else None  # noqa: E731
    managed = SimpleNamespace(bindings=bindings, topology=topology, authority=authority)

    async def no_circles() -> dict[str, frozenset[str]]:
        return {}

    access.current_circles = no_circles  # type: ignore[method-assign]
    places = door_places(
        world.engine, positions=positions_store(world.cfg, world.engine, metrics, access),
        bindings=bindings, member_units=access.member_units, current_circles=no_circles,
        named_rooms=partial(named_viewable_rooms, topology=topology, authority=authority),
        location_unit=world.policy.location_unit)
    app = build_public_door(
        routes=public_routes(
            bindings=bindings, sessions=sessions, screen=screen, documents=documents,
            topology=topology, authority=authority, direct_access=world.access(),
            primary_unit=lambda: UNIT, transcript=transcript, places=places,
            people=door_people(world.engine, managed, room_label=lambda _platform, key: key),
            owed_turns=SqlOwedTurns(world.engine),
            thread_graph=lambda viewer: graph_query_engine(
                world.engine, access, lineage, viewer_access=viewer)),
        operations=public_operations(
            portal_lines=SqlPortalLines(records=world.record_store(), owe_turn=owe_turn),
            direct_access=world.access(), primary_unit=lambda: UNIT, portal_answered=True,
            transcript=transcript, screen=screen),
        metrics=metrics, bindings=bindings, sessions=sessions)
    reader = turn_reads(
        cfg=world.cfg, metrics=metrics, engine=world.engine, access=access, lineage=lineage,
        policy=world.policy, managed=managed, documents=documents, screen=screen)
    built = About(world, await aiohttp_client(app), Scenario(
        world.engine, world.persons, world.policy), documents, topology, reader,
        Reads(access, lineage), (bindings, SqlBindingStore(world.engine)), places)
    for room, person, unit in ((GROUP, OTHER, UNIT), (HIDDEN, OTHER, UNIT),
                               (AWAY, OTHER, AFFILIATE), (OPEN, OTHER, UNIT),
                               (DM[PERSON], PERSON, UNIT), (DM[OTHER], OTHER, UNIT)):
        await built.said(f"line:{room}", "Hello", room=room, person=person, unit=unit)
    return built


@pytest.fixture(autouse=True)
async def stays_private(world, caplog, exported_spans) -> AsyncIterator[None]:
    """Over every flow here: no log, metric label or span names a person, a row or a text."""
    caplog.set_level(logging.DEBUG)
    yield
    spans = exported_spans.get_finished_spans()
    logs = "\n".join(logging.Formatter("%(name)s %(message)s").format(r)
                     for r in caplog.get_records("call") if not r.name.startswith("aiohttp"))
    assert leaks(world, logs, spans) == []
    assert "Quayside" not in logs and "claim:about" not in logs


def _block(prompt: str) -> str:
    start = prompt.index("<asked_about ")
    end = prompt.find("</asked_about>", start)
    return prompt[start:end if end >= 0 else prompt.index("/>", start) + 2]


def _head(prompt: str) -> str:
    return _block(prompt).split(">", 1)[0]


def _from(room: str) -> Any:
    """The lineage a live writer gives a row that rests on what was said in `room`."""
    return Lineage.of({ROW: (message(f"signal:{room}"),)}).to_json()


async def _matter(about: About, key: str = "intention:about", **fields: Any) -> str:
    return await intention(about.scenario, key, **{
        "unit": UNIT, "room": GROUP, "identities": [PERSON], "owed_to": PERSON,
        "content": SAID, "lineage": _from(fields.get("room", GROUP)), **fields})


async def _edge(about: About, source: str, target: str, kind: str) -> None:
    await about.scenario.graph.create(EDGE, {
        "id": "edge:about", "unit": UNIT, "kind": "edge", "basis": "computed", "state": "live",
        "exposure": "external", "writer": "fixture", "type": kind, "src_id": source,
        "dst_id": target, "asserted_at": datetime.now(UTC) - timedelta(hours=1)})


async def _belief(about: About, key: str = "claim:about", **fields: Any) -> str:
    return await claim(about.scenario, key, **{
        "unit": UNIT, "room": GROUP, "content": {"text": SAID},
        "lineage": _from(fields.get("room", GROUP)), **fields})


# --- what resolves -----------------------------------------------------------


async def test_a_thread_is_named_shown_with_where_it_stands_and_anchors_the_pass(about):
    anchor = await _matter(about)
    ref = {"kind": "thread", "id": thread_address(UNIT, anchor)}

    status, body = await about.send(ref)
    _, data = await pass_inputs(about.world, asked_about=about.reader)
    page = await about.page()
    prompt = await about.prompt()

    assert status == 200 and body["outcome"] == "complete", body
    mine, = page["payload"]["items"]
    assert mine["about"] == {**ref, "name": SAID}
    assert SAID in _block(prompt) and 'status="unavailable"' not in _head(prompt)
    for attr in ('kind="thread"', 'form="intention"', 'state="open"', "record=", "at=",
                 f'owed_to="{PERSON}"'):
        assert attr in _head(prompt)
    assert data.about == anchor and data.quotes is None
    assert prompt.index("<asked_about ") < prompt.index("<message_to_consider ")


async def test_nora_keeps_the_handle_of_what_a_message_was_sent_with(about):
    key = await about.said("message:about", f"{SAID} [document c97e2c]")
    await about.send({"kind": "row", "id": key})
    assert await about.name() == SAID
    assert f"{SAID} [document c97e2c]" in _block(await about.prompt())


async def test_a_row_is_shown_with_who_said_it_and_anchors_the_pass(about):
    key = await about.said("message:about", SAID)

    await about.send({"kind": "row", "id": key})
    _, data = await pass_inputs(about.world, asked_about=about.reader)
    name, prompt = await about.name(), await about.prompt()

    assert name == SAID and SAID in _block(prompt) and data.about == key
    for attr in ('kind="row"', 'form="message"', f'by="{OTHER}"', "at="):
        assert attr in _head(prompt)


async def test_a_row_revised_since_is_read_at_its_current_revision(about):
    key = await _belief(about, asserted_at=datetime.now(UTC) - timedelta(hours=2))
    await about.send({"kind": "row", "id": key})

    async with about.world.engine.connect() as conn:
        held = dict((await conn.execute(
            sa.select(CLAIM).where(CLAIM.c.id == key))).mappings().one())
    await about.scenario.graph.revise(CLAIM, held | {
        "id": "claim:about-now", "replaces": key, "asserted_at": datetime.now(UTC),
        "content": {"text": "Quayside supper on Sunday"}})
    name, prompt = await about.name(), await about.prompt()

    assert name == "Quayside supper on Sunday" and name in _block(prompt) and SAID not in prompt


@pytest.mark.parametrize("asked", [True, False])
async def test_the_pass_walks_the_graph_from_what_it_was_asked_about(about, asked):
    """The real pass assembler: a matter of a room Ada is in, and what it rests on, are shown to
    her pass, so that Nora can cite and revise it, only when it is asked about."""
    anchor = await _matter(about, content="Unrelated generated words")
    basis = await _belief(about, "claim:about-basis", content={"text": "Another generated line"})
    await _edge(about, anchor, basis, "rests_on")
    await about.send({"kind": "thread", "id": thread_address(UNIT, anchor)} if asked else None)
    ctx, _ = await pass_inputs(about.world, asked_about=about.reader)
    now, reads = datetime.now(UTC), about.reads
    floor = engagement_floor(ctx, display_name="Nora", tagger_name="", context_window=40, now=now,
                             catalogue="")

    _, _, shown = await EngagementGraph(
        reads.access, memory_wire.message_graph_ids(about.world.engine, *reads),
        memory_wire.pass_assembler(about.world.engine, *reads, FakeQueryEmbedder(), None),
    ).prompt("called", ctx, floor=floor, unit=UNIT, display_name="Nora", now=now,
             header=TAG_HEADER, room=Room(
                 platform=PORTAL, conversation_id=PERSON, roster_source=None,
                 access=reads.access, tagger=ctx.tagger, self_ids=frozenset(),
                 trigger_message_ids=()))

    assert ({anchor, basis} <= shown) is asked and ({anchor, basis} & shown != set()) is asked


async def test_a_belief_from_ones_own_direct_room_is_shown(about):
    await about.send({"kind": "row", "id": await _belief(
        about, room=DM[PERSON], identities=[PERSON])})

    name, prompt = await about.name(), await about.prompt()

    assert name == SAID and SAID in _block(prompt)
    assert f'subject="{PERSON}"' in _head(prompt) and 'state="current"' in _head(prompt)


async def test_a_belief_from_anothers_direct_room_is_not_shown(about):
    await about.send({"kind": "row", "id": await _belief(
        about, room=DM[OTHER], identities=[PERSON])})

    assert SAID not in _block(await about.prompt())


async def test_a_document_of_the_portal_room_is_shown_by_its_title(about):
    key = await about.document(SAID, platform=PORTAL, room=PERSON)

    await about.send({"kind": "document", "id": key})
    name, prompt = await about.name(), await about.prompt()

    assert name == SAID and SAID in _block(prompt) and f'record="{key}"' in _head(prompt)
    assert f'by="{PERSON}"' in _head(prompt) and 'state="active"' in _head(prompt)


async def _revised(about: About, key: str, times: int) -> None:
    """Revise the belief `key` so many times over."""
    async with about.world.engine.connect() as conn:
        held = dict((await conn.execute(
            sa.select(CLAIM).where(CLAIM.c.id == key))).mappings().one())
    start = datetime.now(UTC) - timedelta(minutes=30)
    for index in range(times):
        held |= {"id": f"{key}-{index}", "replaces": held["id"],
                 "asserted_at": start + timedelta(minutes=index)}
        await about.scenario.graph.revise(CLAIM, held)


async def test_a_row_revised_past_the_bound_loses_only_its_own_name(about):
    deep, plain = await _belief(about, "claim:about-deep"), await _belief(about)
    await _revised(about, deep, HOLDING_BUDGET.revision_hops + 1)
    await about.send({"kind": "row", "id": plain})
    await about.send({"kind": "row", "id": deep})

    page = await about.page()
    ctx, _ = await pass_inputs(about.world, asked_about=about.reader)

    assert {m["about"]["id"]: m["about"]["name"] for m in page["payload"]["items"]} == {
        plain: SAID, deep: None}
    assert page["from"]["complete"] and page["from"]["failed"] == []
    assert ctx.asked_about == AskedAbout(missing="unread")
    # The line the turn answers has a block for it: only the earlier one says it in the transcript.
    assert [row.about for row in ctx.transcript] == [f"row: {SAID}", None]


async def test_an_earlier_line_still_says_what_it_was_about(about):
    """«why?» about a matter, then «move it»: the second turn knows what `it` is. A thing the room
    may not show keeps its name out of the prompt, though its reader sees it on the page."""
    shared = await about.document(f"Shared {SAID}", platform="signal", room=GROUP)
    await about.send({"kind": "row", "id": await _belief(about)})
    await about.send({"kind": "document", "id": shared}, text="Fixture and this?")
    anyone = await about.said("message:open", "Open words", room=OPEN)
    await about.send({"kind": "row", "id": anyone}, text="Fixture and that?")
    await about.send(text="Fixture move it")

    ctx, _ = await pass_inputs(about.world, asked_about=about.reader)
    names = [m["about"] and m["about"]["name"] for m in (await about.page())["payload"]["items"]]

    assert [(row.body, row.about) for row in ctx.transcript] == [
        ("Fixture why?", f"row: {SAID}"), ("Fixture and this?", "document"),
        ("Fixture and that?", "row"),        ("Fixture move it", None)]
    assert names == [None, "Open words", f"Shared {SAID}", SAID] and ctx.asked_about is None


async def test_earlier_names_that_cannot_be_read_leave_the_kind(about):
    await about.send({"kind": "row", "id": await _belief(about)})
    await about.send(text="Fixture move it")

    about.topology.down = True
    ctx, _ = await pass_inputs(about.world, asked_about=about.reader)

    assert [row.about for row in ctx.transcript] == ["row", None]


@pytest.mark.parametrize(("title", "shown"), [
    (f"Screened {SAID}", None), ("Quayside 22.3193, 114.1694", "Quayside ")])
async def test_a_documents_title_is_released_as_any_other_text(about, title, shown):
    await about.send({"kind": "document", "id": await about.document(
        title, platform=PORTAL, room=PERSON)})

    name, prompt = await about.name(), await about.prompt()

    assert (name is None) if shown is None else name.startswith(shown)
    assert "114.1694" not in f"{name}{prompt}" and "Screened" not in prompt
    assert ("Quayside" in _block(prompt)) is (shown is not None)


async def test_a_document_whose_room_was_lost_during_the_read_has_no_name(about):
    """Access is asked again once the documents are read."""
    key, asked = uuid4(), 0
    await about.documents.create(
        document_id=key, platform="signal", conversation_id=GROUP, created_by=OTHER,
        revision=RevisionIn(SAID, {}, SAID, "a" * 64, (), OTHER))
    ref = AboutReference("document", str(key))

    async def rooms(_viewer: str) -> frozenset[tuple[str, str]]:
        nonlocal asked
        asked += 1
        return frozenset({("signal", GROUP)}) if asked <= kept else frozenset()

    names = AskedAboutDocuments(
        store=about.documents, named_rooms=rooms, screen=lambda _: None).names
    kept = 2
    assert await names(PERSON, frozenset({ref})) == {ref: SAID}
    kept, asked = 1, 0
    assert await names(PERSON, frozenset({ref})) == {}


async def test_the_documents_of_a_page_are_read_together(about):
    keys = [await about.document(f"{SAID} {n}", platform=PORTAL, room=PERSON) for n in range(5)]
    refs = frozenset(AboutReference("document", key) for key in keys)

    async def rooms(_viewer: str) -> frozenset[tuple[str, str]]:
        return frozenset()

    statements: list[str] = []
    listen = (about.world.engine.sync_engine, "before_cursor_execute",
              lambda _c, _cur, statement, *_: statements.append(statement))
    sa.event.listen(*listen)
    try:
        found = await AskedAboutDocuments(
            store=about.documents, named_rooms=rooms, screen=lambda _: None).names(PERSON, refs)
    finally:
        sa.event.remove(*listen)

    assert len(found) == 5 and len(statements) == 1


# --- what does not, and tells nothing ----------------------------------------


async def _out_of_reach(about: About, case: str) -> dict[str, str]:
    """A reference that must not resolve, to something that exists wherever it can."""
    row, thread = (lambda key: {"kind": "row", "id": key}), (
        lambda key, unit=UNIT: {"kind": "thread", "id": thread_address(unit, key)})
    match case:
        case "a hidden room's row":
            return row(await about.said("message:about", SAID, room=HIDDEN))
        case "a hidden room's thread":
            return thread(await _matter(about, room=HIDDEN, owed_to=OTHER, identities=[OTHER]))
        case "an affiliate unit's thread":
            return thread(await _matter(about, room=AWAY, unit=AFFILIATE), AFFILIATE)
        case "an affiliate unit's thread under this unit":
            return thread(await _matter(about, room=AWAY, unit=AFFILIATE))
        case "an affiliate unit's row":
            return row(await about.said("message:about", SAID, room=AWAY, unit=AFFILIATE))
        case "a row of Ben's direct room":
            return row(await about.said("message:about", SAID, room=DM[OTHER]))
        case "a belief from Ben's direct room":
            return row(await _belief(about, room=DM[OTHER]))
        case "a row of Ada's direct room":
            return row(await about.said("message:about", SAID, room=DM[PERSON], person=PERSON))
        case "a row kept internal":
            return row(await _belief(about, exposure="internal"))
        case "a row forgotten":
            key = await _belief(about)
            await _forget(about, key)
            return row(key)
        case "a row screened":
            return row(await _belief(about, content={"text": f"Screened {SAID}"}))
        case "a child, no thread":
            parent, child = await _matter(about, "intention:about-parent"), await _matter(about)
            await _edge(about, child, parent, "serves")
            return thread(child)
        case "a person nobody lists":
            return {"kind": "person", "id": "person-nobody"}
        case "a place that is not there":
            return {"kind": "place", "id": "place:0123456789ab"}
        case "a document that is not there":
            return {"kind": "document", "id": str(uuid4())}
        case "no document id":
            return {"kind": "document", "id": "not-a-uuid"}
        case "no address":
            return {"kind": "thread", "id": "not-an-address"}
    return row("claim:about-absent")


async def _forget(about: About, key: str) -> None:
    async with about.world.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=f"forget:{key}", unit=UNIT, kind="item", table_name="forget_request"))
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            graph_id=f"forget:{key}", unit=UNIT, author=PERSON, delete_now=False,
            targets=[key], asserted_at=datetime.now(UTC)))


@pytest.mark.parametrize("case", [
    "a hidden room's row", "a hidden room's thread", "an affiliate unit's thread",
    "an affiliate unit's thread under this unit", "an affiliate unit's row",
    "a row of Ben's direct room", "a belief from Ben's direct room",
    "a row of Ada's direct room", "a row kept internal", "a row forgotten", "a row screened",
    "a child, no thread", "a person nobody lists", "a place that is not there",
    "a document that is not there", "no document id", "no address", "an absent row"])
async def test_what_the_person_may_not_see_or_is_not_there_is_taken_and_unavailable_alike(
    about, case,
):
    ref = await _out_of_reach(about, case)

    status, body = await about.send(ref)
    _, data = await pass_inputs(about.world, asked_about=about.reader)
    page, prompt = await about.page(), await about.prompt()

    assert status == 200 and body["outcome"] == "complete"
    assert set(body["payload"]) == {"id", "kind", "subject", "outcome", "recorded_at"}
    assert page["payload"]["items"][0]["about"] == {**ref, "name": None}
    assert page["from"]["complete"] and page["from"]["failed"] == []
    assert _head(prompt).startswith(UNAVAILABLE.format(ref["kind"])) and GONE in _head(prompt)
    assert _block(prompt).endswith("/>") and data.about is None
    assert "Quayside" not in prompt and ref["id"] not in prompt


async def test_a_group_rooms_document_is_named_to_its_reader_and_does_not_cross_into_the_room(
    about,
):
    key = await about.document(SAID, platform="signal", room=GROUP)

    await about.send({"kind": "document", "id": key})
    name, prompt = await about.name(), await about.prompt()

    assert name == SAID
    assert _head(prompt).startswith(UNAVAILABLE.format("document")) and SAID not in prompt


@pytest.mark.parametrize("room,unit,shown", [(GROUP, UNIT, True), (AWAY, AFFILIATE, False)])
@pytest.mark.parametrize("kind", ["person", "place"])
async def test_a_person_and_a_place_are_told_to_nora_in_the_primary_unit_alone(
    about, kind, room, unit, shown,
):
    await about.member(PERSON, room, "Ada")
    await about.member("person-cleo", room, "Cleo Quayside")
    key = "person-cleo" if kind == "person" else await about.place("Cleo Quayside", unit)

    await about.send({"kind": kind, "id": key})
    name, prompt = await about.name(), await about.prompt()

    assert name == "Cleo Quayside"
    if shown:
        assert f'<asked_about kind="{kind}" record="{key}"' in _block(prompt)
        assert "Cleo Quayside" in _block(prompt)
    else:
        assert _head(prompt).startswith(UNAVAILABLE.format(kind)) and "Quayside" not in prompt


@pytest.mark.parametrize("room", [HIDDEN, OPEN, "held"])
async def test_a_person_the_reader_may_not_see_now_is_named_to_nobody(about, room):
    """Listed only where the reader is not, or while a change of their identity is open."""
    await about.member("person-cleo", GROUP if room == "held" else room, "Cleo Quayside")
    if room == "held":
        await about.listed[1].hold_identity(person_id="person-cleo", operation_id="op-hold")

    await about.send({"kind": "person", "id": "person-cleo"})
    assert await about.name() is None and "Quayside" not in (prompt := await about.prompt())
    assert _head(prompt).startswith(UNAVAILABLE.format("person")) and GONE in _head(prompt)


@pytest.mark.parametrize("name,shown", [
    ("Quayside hall", "Quayside hall"), ("Screened hall", None),
    ("Hall 22.41234, 114.12345", "Hall [location withheld]")])
async def test_a_places_name_is_released_as_any_other_text(about, name, shown):
    await about.member(PERSON, GROUP, "Ada")

    await about.send({"kind": "place", "id": await about.place(name, UNIT)})

    assert await about.name() == shown


async def test_what_the_person_may_see_and_the_room_may_not_show_is_named_and_unavailable(about):
    """A room open to anybody has no list of who was party to it, so nothing of it crosses."""
    key = await about.said("message:about", SAID, room=OPEN)

    await about.send({"kind": "row", "id": key})
    name, prompt = await about.name(), await about.prompt()

    assert name == SAID
    assert _head(prompt).startswith(UNAVAILABLE.format("row")) and SAID not in prompt


async def test_what_went_between_the_message_and_its_turn_is_unavailable(about):
    key = await about.said("message:about", SAID)
    await about.send({"kind": "row", "id": key})
    assert await about.name() == SAID

    async with about.world.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.graph_id == key).values(
            hidden_at=int(datetime.now(UTC).timestamp() * 1000)))
    name, prompt = await about.name(), await about.prompt()

    assert name is None and _head(prompt).startswith(UNAVAILABLE.format("row"))
    assert SAID not in prompt


async def test_a_replay_leaves_it_unavailable(about):
    await about.send({"kind": "row", "id": await _belief(about)})

    ctx, _ = await pass_inputs(about.world, asked_about=about.reader, as_of=datetime.now(UTC))

    assert ctx.message.about is not None and ctx.asked_about == AskedAbout(missing="unread")


async def test_reads_that_fail_leave_the_line_without_a_name_and_the_turn_told_so(about):
    await about.send({"kind": "row", "id": await _belief(about)})

    about.topology.down = True
    page, prompt = await about.page(), await about.prompt()

    line, = page["payload"]["items"]
    assert line["text"] == "Fixture why?" and line["about"]["name"] is None
    assert page["from"]["failed"] == ["graph.messages.about"]
    assert _head(prompt).startswith(UNAVAILABLE.format("row")) and UNREAD in _head(prompt)


async def test_a_turn_with_no_reader_says_it_is_unavailable(about):
    await about.send({"kind": "row", "id": await _belief(about)})

    nora = process(about.world, Echo())
    try:
        await nora.run_next()
    finally:
        await nora.close()

    assert _head(nora.model.shown[0]["prompt"]).startswith(UNAVAILABLE.format("row"))


# --- the operation -----------------------------------------------------------


@pytest.mark.parametrize("ref", [
    {"kind": "room", "id": "x"}, {"kind": "row"}, {"kind": "row", "id": ""},
    {"kind": "row", "id": " x"}, {"kind": "row", "id": "a\x00b"}, {"kind": "row", "id": "x" * 513},
    {"kind": "row", "id": "x", "label": "Fixture words"}, "row"])
async def test_an_unknown_kind_or_a_malformed_reference_is_a_bad_request(about, ref):
    status, _ = await about.send(ref)

    assert status == 400 and (await about.page())["payload"]["items"] == []


@pytest.mark.parametrize("other", [
    {"kind": "row", "id": "claim:about-other"}, {"kind": "thread", "id": "claim:about"}, None])
async def test_the_same_operation_with_another_about_or_none_is_rejected(about, other):
    ref, op_id = {"kind": "row", "id": "claim:about"}, str(uuid4())
    first = await about.send(ref, op_id=op_id)

    same, changed = await about.send(ref, op_id=op_id), await about.send(other, op_id=op_id)

    assert same[1]["payload"] == first[1]["payload"]
    assert (changed[1]["outcome"], changed[1]["payload"]) == ("rejected", None)
    async with about.world.engine.connect() as conn:
        assert await conn.scalar(sa.select(sa.func.count()).select_from(BRIDGE_WORK)) == 1


async def test_a_message_about_nothing_is_recorded_owed_and_shown_as_before(about):
    async def never(*_: Any) -> Any:
        raise AssertionError("nothing was asked about")

    _, body = await about.send()
    async with about.world.engine.connect() as conn:
        payload = (await conn.execute(sa.select(BRIDGE_WORK.c.payload))).scalar_one()
        raw = (await conn.execute(sa.select(MESSAGES.c.raw_json).where(
            MESSAGES.c.id == int(body["payload"]["subject"])))).scalar_one()
    line, = (await about.page())["payload"]["items"]
    prompt = await about.prompt(AboutReads(never, never))

    assert "about" not in payload["message"] and "about" not in json.loads(raw)
    assert line["about"] is None and "asked_about" not in prompt
