"""A draft from the words Nora proposes to the room that hears them: the real door, store, relay
and guards on real Postgres, with the platform a fake. Each access rule of the approval is broken
once. Generated placeholders."""

# ruff: noqa: F811 - pytest resolves the imported engine fixture.

from __future__ import annotations

import asyncio
import functools
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from nora.access import IdentityAccess
from nora.agent.relay import Relay
from nora.app.api import build_public_door
from nora.app.draft_send import DraftSender
from nora.conversation import SqlDrafts, approval_operations_route, drafts_route
from nora.conversation.adapters.tools.drafts import _make_draft_create
from nora.conversation.app.drafts import Approvals
from nora.conversation.domain.drafts import (
    SEND_LOST_AFTER,
    SENDS_WITHIN,
    WAITS_FOR,
    Draft,
    DraftRoom,
    NewDraft,
)
from nora.doctrine.loader import DoctrineStore
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.api import OperationOutcome
from nora.domain.changes import draft_change
from nora.domain.identity import room_handle
from nora.domain.lineage import PORTAL
from nora.domain.managed import room_scope_id
from nora.domain.models import NormalizedMessage, PersonRef
from nora.domain.ports import SendResult
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, viewer_scopes
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing.fakes import FakeAdapter, FakeRecordStore
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.infra.test_item_registration import engine  # noqa: F401
from tests.test_doctrine_loader import write
from tests.web.test_intake_operations_v1 import _person

T0 = datetime(2026, 10, 5, 9, 0, tzinfo=UTC)
ADA, BEN, OLD_ADA = "generated-ada", "generated-ben", "generated-ada-before"
TOKENS = {who: f"synthetic-draft-token-{n}" for n, who in enumerate((ADA, BEN, OLD_ADA))}
UNIT, HERE, THERE = "generated-unit", "generated-here", "generated-there"
WORDS = "The generated dinner moves to eight"
LEAK = "Generated words with CANARY-1 in them"
SCREENED = "generated-screened"
OPERATIONS = "/v1/intake/operations"


class Platform(FakeAdapter):
    """A platform that can be down, answer unsurely or hold the message until released."""

    def __init__(self) -> None:
        super().__init__()
        self.state = "up"
        self.unsure = False
        self.dies = False

    async def send(self, target: Any, text: str, *args: Any, **kwargs: Any) -> SendResult:
        if self.dies:
            self.sent.append((target, text))
            raise asyncio.CancelledError
        result = await super().send(target, text, *args, **kwargs)
        return replace(result, ok=False, uncertain=True) if self.unsure else result


class Slots:
    def __init__(self) -> None:
        self.free = True

    def try_acquire(self, _key: Any) -> bool:
        return self.free

    def release_and_dispatch(self, _key: Any) -> None:
        return None


class World:
    def __init__(self, engine: Any, tmp_path: Any) -> None:
        self.engine, self.now = engine, T0
        self.drafts = SqlDrafts(engine)
        self.platform, self.slots, self.records = Platform(), Slots(), FakeRecordStore()
        self.metrics = Metrics()
        self.access: Any = None
        self.members(there={ADA, BEN})
        doctrine = tmp_path / "doctrine"
        doctrine.mkdir()
        write(doctrine, "constraints.md", name="guardrails", order=40,
              body="# Guardrails\nBe kind.")
        self.doctrine = DoctrineStore(doctrine, canary="CANARY-1", display_name="Nora",
                                      metrics=self.metrics)
        self.client: Any = None

    def clock(self) -> datetime:
        return self.now

    def members(self, *, there: set[str], merged: bool = False) -> None:
        rooms = tuple(Conversation(
            "signal", frozenset({room}), frozenset(people), primary_id=room, unit=UNIT, label=room,
        ) for room, people in ((HERE, {ADA, BEN}), (THERE, there)))
        self.policy = Policy(rooms, dm_persons=frozenset({ADA}), _primary=UNIT,
                             _by_id={("signal", r.primary_id): r for r in rooms})
        people = (ADA, BEN) if merged else (ADA, BEN, OLD_ADA)
        self.access = IdentityAccess.for_files(
            Persons({p: PersonRef(p, p.title()) for p in people}, {},
                    _subject_aliases={OLD_ADA: ADA} if merged else {}), self.policy)

    async def check(self, **asked: Any) -> Any:
        return await self.access.check(**asked)

    async def former_persons(self, person_id: str) -> tuple[str, ...]:
        return await self.access.former_persons(person_id)

    async def canonical_person(self, person_id: str) -> str | None:
        return await self.access.canonical_person(person_id)

    def relay(self) -> Relay:
        async def _state(_platform: str) -> Any:
            return self.platform.state

        return Relay(policy=self.policy, access=self.access, slots=self.slots, transport=_state,
                     drafts=self.drafts)

    async def say(self) -> None:
        """One look of the running Nora."""
        await DraftSender(
            drafts=self.drafts, relay=self.relay(), access=self, records=self.records,
            adapters={"signal": self.platform}, doctrine_store=self.doctrine, canary="CANARY-1",
            metrics=self.metrics, content_checks=True, clock=self.clock).send_approved()

    async def propose(self, asker: str = ADA, text: str = WORDS, room: str = THERE,
                      source: DraftRoom | None = None) -> Draft:
        return await self.drafts.add(NewDraft(
            asker, asker.title(), source or DraftRoom("signal", HERE), DraftRoom("signal", room),
            text), now=self.now)

    async def ask(
        self, method: str, path: str, who: str = ADA, body: Any = None,
    ) -> tuple[int, Any]:
        resp = await self.client.request(
            method, path, headers={"Authorization": f"Bearer {TOKENS[who]}",
                                   "Content-Type": "application/json"},
            data=None if body is None else json.dumps(body))
        return resp.status, await resp.json()

    async def approve(self, draft: Draft | UUID, who: str = ADA, op: str | None = None) -> Any:
        subject = draft if isinstance(draft, UUID) else draft.id
        return (await self.ask("POST", OPERATIONS, who, {
            "id": op or str(uuid4()), "kind": "approval", "subject": str(subject)}))[1]

    async def shown(self, draft: Draft, who: str = ADA) -> Any:
        return (await self.ask("GET", f"/v1/graph/drafts/{draft.id}", who))[1]["payload"]

    def heard(self) -> list[tuple[str, str]]:
        return [(target.conversation_id, text) for target, text in self.platform.sent]


def _view(who: str, room: str) -> Statement:
    return Statement(Identity(who), Action.VIEW,
                     ResourceAddress(ResourceKind.GROUP_ROOM, f"signal/{room}"),
                     Effect.ALLOW, authored())


@pytest.fixture
async def world(engine: Any, aiohttp_client: Any, tmp_path: Any) -> World:
    world = World(engine, tmp_path)
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    for who, token in TOKENS.items():
        await _person(bindings, sessions, who, token)
    statements, grants = FakeStatementRecord(), FakeGrantStore()
    topology = FakeTopologySource(
        rooms={room_scope_id("signal", room): (UNIT, False) for room in (HERE, THERE)},
        units={UNIT: "generated-home"}, workspaces={"generated-home"})
    authority = AuthorityService(bindings, statements, grants, topology)
    await statements.change(add=(_view(ADA, HERE), _view(ADA, THERE)), operation_id="op-seed")
    await authority.publish()
    common: dict[str, Any] = {
        "drafts": world.drafts, "access": world, "clock": world.clock,
        "screen": lambda text: "leak" if SCREENED in text else None}
    world.client = await aiohttp_client(build_public_door(
        routes=(drafts_route(
            **common, room_label=lambda _platform, room: f"Room {room}",
            viewer_access=functools.partial(
                viewer_scopes, topology=topology, authority=authority)),),
        operations=(approval_operations_route(**common, sent=True),),
        metrics=world.metrics, bindings=bindings, sessions=sessions))
    return world


async def test_approved_words_are_said_once_and_unchanged_under_the_askers_name(world):
    draft = await world.propose()
    assert (await world.shown(draft))["state"] == "waiting"
    await world.say()
    assert world.heard() == []

    answer = await world.approve(draft)
    assert answer["outcome"] == "complete"
    assert (answer["payload"]["outcome"], answer["payload"]["state"]) == ("complete", "approved")
    await world.say()
    await world.say()

    assert world.heard() == [(THERE, f"{ADA.title()}: {WORDS}")]
    shown = await world.shown(draft)
    assert (shown["state"], shown["text"], shown["said_as"]) == ("sent", WORDS, ADA.title())
    assert shown["room"] == {"id": room_handle(f"signal:{THERE}"), "name": f"Room {THERE}"}


async def test_an_approval_is_used_once_and_its_repeat_is_the_same_record(world):
    draft, op = await world.propose(), str(uuid4())
    first = await world.approve(draft, op=op)
    assert (await world.approve(draft, op=op))["payload"] == first["payload"]

    again = await world.approve(draft)
    assert again["outcome"] == "rejected"
    assert again["payload"]["reason"] == "draft_not_waiting"
    await world.say()
    assert (await world.approve(draft))["payload"]["state"] == "sent"
    await world.say()
    assert len(world.heard()) == 1

    other = await world.propose()
    assert (await world.approve(other, op=op))["payload"]["reason"] == "operation_conflict"
    assert (await world.shown(other))["state"] == "waiting"
    _, back = await world.ask("GET", f"{OPERATIONS}/{op}")
    assert (back["payload"]["subject"], back["payload"]["state"]) == (str(draft.id), "sent")
    assert (await world.ask("GET", f"{OPERATIONS}/{op}", BEN))[1]["outcome"] == "nothing_found"


async def test_two_approvals_at_once_are_one(world):
    draft = await world.propose()
    answers = await asyncio.gather(
        *(world.drafts.approve(frozenset({ADA}), draft.id, approval_id=uuid4(), now=T0)
          for _ in range(6)))
    assert sum(answer is not None for answer in answers) == 1
    await asyncio.gather(world.say(), world.say())
    assert len(world.heard()) == 1


async def test_a_changed_draft_takes_the_place_of_the_one_before(world):
    before = await world.propose()
    after = await world.propose(text="The generated dinner moves to nine")

    answer = await world.approve(before)
    assert (answer["payload"]["reason"], answer["payload"]["state"]) == (
        "draft_not_waiting", "lapsed")
    assert (await world.shown(before))["reason"] == "replaced"
    await world.approve(after)
    await world.say()
    assert world.heard() == [(THERE, f"{ADA.title()}: The generated dinner moves to nine")]


async def test_somebody_elses_draft_and_a_missing_one_answer_the_same(world):
    draft, op = await world.propose(), str(uuid4())

    def _same(body: Any) -> Any:
        return {**body, "when": None, "payload": body["payload"] and {
            **body["payload"], "subject": None, "recorded_at": None}}

    theirs = _same(await world.approve(draft, BEN, op))
    assert theirs["payload"]["reason"] == "no_such_draft"
    assert theirs == _same(await world.approve(uuid4(), BEN, op))
    one, none = [(await world.ask("GET", f"/v1/graph/drafts/{ref}", BEN)) for ref in (
        draft.id, uuid4())]
    assert (one[0], _same(one[1])) == (none[0], _same(none[1]))
    assert (await world.ask("GET", "/v1/graph/drafts", BEN))[1]["payload"]["items"] == []
    await world.say()
    assert world.heard() == [] and (await world.shown(draft))["state"] == "waiting"


async def test_an_asker_who_lost_the_room_cannot_approve_and_is_not_told_its_name(world):
    draft = await world.propose(BEN)
    assert (await world.shown(draft, BEN))["room"] is None  # Ben may not view it
    world.members(there={ADA})
    assert (await world.approve(draft, BEN))["outcome"] == "denied"
    assert (await world.shown(draft, BEN))["state"] == "waiting"


async def test_a_room_lost_between_the_approval_and_the_send_hears_nothing(world):
    draft = await world.propose()
    await world.approve(draft)
    world.members(there={BEN})
    await world.say()
    assert world.heard() == []
    shown = await world.shown(draft)
    assert (shown["state"], shown["reason"]) == ("refused", "not_allowed")


@pytest.mark.parametrize("words", [LEAK, "**Loud** generated words"], ids=[
    "her instructions", "would be changed on the way"])
async def test_what_a_guard_refuses_is_not_said_and_the_asker_is_told(world, words):
    draft = await world.propose(text=words)
    assert (await world.approve(draft))["outcome"] == "complete"
    await world.say()
    assert world.heard() == [] and world.records.rows == []
    shown = await world.shown(draft)
    assert (shown["state"], shown["reason"]) == ("refused", "guard")


async def test_words_the_screen_holds_back_are_neither_shown_nor_approved(world):
    draft = await world.propose(text=f"{SCREENED} words")
    shown = await world.shown(draft)
    assert (shown["text"], shown["state"], shown["reason"]) == (None, "refused", "guard")
    assert (await world.approve(draft))["payload"]["reason"] == "draft_not_waiting"


async def test_a_draft_and_an_approval_each_lapse(world):
    draft = await world.propose()
    late = await world.propose(BEN)
    world.now = T0 + WAITS_FOR
    assert (await world.approve(draft))["payload"]["state"] == "lapsed"
    assert (await world.shown(draft))["reason"] == "expired"
    assert await world.drafts.approve(
        frozenset({BEN}), late.id, approval_id=uuid4(), now=world.now) is None

    await world.say()
    assert (await world.drafts.find(frozenset({ADA}), draft.id)).settled_at == world.now

    draft = await world.propose()
    await world.approve(draft)
    world.platform.state = "reconnecting"
    await world.say()
    assert (await world.shown(draft))["state"] == "approved"
    world.now += SENDS_WITHIN
    assert (await world.shown(draft))["reason"] == "unreachable"
    world.platform.state = "up"
    await world.say()
    assert world.heard() == []
    shown = await world.shown(draft)
    assert (shown["state"], shown["reason"]) == ("refused", "unreachable")


async def test_a_busy_room_is_waited_for(world):
    draft = await world.propose()
    await world.approve(draft)
    world.slots.free = False
    await world.say()
    assert (await world.shown(draft))["state"] == "approved"
    world.slots.free = True
    await world.say()
    assert (await world.shown(draft))["state"] == "sent"


async def test_a_send_that_may_have_happened_is_never_sent_again(world):
    unsure = await world.propose()
    world.platform.unsure = True
    await world.approve(unsure)
    await world.say()
    await world.say()
    assert (await world.shown(unsure))["state"] == "uncertain"
    assert len(world.heard()) == 1

    world.platform.dies = True
    lost = await world.propose()
    await world.approve(lost)
    with pytest.raises(asyncio.CancelledError):
        await world.say()
    world.platform.dies = False
    await world.say()
    assert (await world.shown(lost))["state"] == "approved"
    world.now += SEND_LOST_AFTER
    assert (await world.shown(lost))["state"] == "uncertain"
    await world.say()
    assert len(world.heard()) == 2
    assert (await world.shown(lost))["settled_at"] is not None


async def test_drafts_are_paged_newest_first_and_follow_a_merged_person(world):
    made = []
    for n in range(5):
        world.now = T0 + timedelta(minutes=n)
        made.append(await world.propose(OLD_ADA if n == 0 else ADA, text=f"Generated {n}"))
    world.members(there={ADA, BEN}, merged=True)
    seen, cursor, orders = [], "", set()
    while cursor is not None:
        _, body = await world.ask(
            "GET", "/v1/graph/drafts?limit=2" + (f"&cursor={cursor}" if cursor else ""))
        page = body["payload"]
        seen += [item["id"] for item in page["items"]]
        orders.add(page["order"])
        assert page["complete"] is True
        cursor = page["next_cursor"]
    assert seen == [str(draft.id) for draft in reversed(made)]
    assert orders == {"made_at desc,id desc"}
    assert (await world.ask("GET", "/v1/graph/drafts?cursor=bm90"))[0] == 400


async def test_access_that_cannot_be_asked_is_unavailable(world, monkeypatch):
    draft = await world.propose()

    async def _down(**_asked: Any) -> Any:
        raise ConnectionError("access unreachable")

    monkeypatch.setattr(world, "check", _down)
    answer = await world.approve(draft)
    assert (answer["outcome"], answer["payload"]) == ("unavailable", None)
    assert (await world.shown(draft))["state"] == "waiting"


async def test_no_approval_is_taken_while_nobody_would_send_it(world):
    draft = await world.propose()
    answer = await Approvals(
        drafts=world.drafts, access=world, screen=lambda _text: None, sent=False,
        clock=world.clock).take(actor=ADA, operation_id=uuid4(), draft_id=draft.id)
    assert answer.outcome is OperationOutcome.UNAVAILABLE
    assert (await world.shown(draft))["state"] == "waiting"


async def test_every_change_tells_the_asker_alone(world, monkeypatch):
    told = []

    async def _publish(_conn: Any, change: Any) -> None:
        told.append(change)

    monkeypatch.setattr("nora.conversation.adapters.drafts_store.publish", _publish)
    draft = await world.propose()
    await world.approve(draft)
    await world.say()
    assert told == [draft_change(ADA)] * 4  # made, approved, taken, sent
    await world.propose()
    world.now += WAITS_FOR
    await world.say()
    assert told == [draft_change(ADA)] * 6  # made, lapsed


def _tool(world: World, *, tagger: str | None = ADA, platform: str = "signal",
          conversation: str = HERE, relay_turn: bool = False, line: str = "") -> Any:
    class Deps:
        store = world.records
        message = SimpleNamespace(conversation_id=conversation, sender_id=conversation,
                                  message_id=line) if line else None
        metrics, relay, grant = world.metrics, world.relay(), None
        relay_requester = PersonRef(tagger, tagger.title()) if tagger else None
        relay_platform, conversation_id = platform, conversation
        now_fn = staticmethod(world.clock)

    Deps.relay_turn = relay_turn
    return _make_draft_create(Deps)


async def test_the_tool_saves_plain_words_and_sends_nothing(world):
    result = await _tool(world)(room=room_handle(f"signal:{THERE}"), text=f"**{WORDS}**")
    assert (result["status"], result["text"]) == ("ok", WORDS)
    _, body = await world.ask("GET", "/v1/graph/drafts")
    (item,) = body["payload"]["items"]
    assert (item["text"], item["state"]) == (WORDS, "waiting")
    assert world.heard() == []


async def test_a_draft_asked_for_in_the_portal_can_be_approved(world):
    line = await world.records.append(message=NormalizedMessage(
        platform=PORTAL, conversation_id=ADA, conversation_type="dm", sender_id=ADA,
        sender_name="Ada", body="Generated words", timestamp=1, raw={},
        message_id="generated-operation"), person_id=ADA)
    result = await _tool(world, platform=PORTAL, conversation=ADA, line="generated-operation")(
        room=room_handle(f"signal:{THERE}"), text=WORDS)
    assert result["status"] == "ok"
    _, body = await world.ask("GET", "/v1/graph/drafts")
    (item,) = body["payload"]["items"]
    assert item["message"] == str(line)
    await world.approve(UUID(item["id"]))
    await world.say()
    assert world.heard() == [(THERE, f"{ADA.title()}: {WORDS}")]


@pytest.mark.parametrize("asked", [
    {"tagger": None}, {"relay_turn": True}, {"room": "generated-elsewhere"},
    {"room": room_handle(f"signal:{HERE}")}, {"text": "  "}, {"text": "x" * 1801}, {"lost": True},
], ids=["nobody asked", "a relayed turn", "no such room", "the same room", "no words", "too long",
        "a room the asker is not in"])
async def test_the_tool_saves_nothing_it_could_not_send(world, asked):
    if asked.pop("lost", False):
        world.members(there={BEN})
    room, text = asked.pop("room", room_handle(f"signal:{THERE}")), asked.pop("text", WORDS)
    result = await _tool(world, **asked)(room=room, text=text)
    assert result["status"] == "refused" and result["note"]
    assert await world.drafts.page(frozenset({ADA}), before=None, limit=5) == ()

