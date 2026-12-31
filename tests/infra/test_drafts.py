"""A draft from the words Nora proposes to the room that hears them: the real door, store, relay
and guards on real Postgres, with the platform a fake. Each access rule of the approval is broken
once. Generated placeholders."""

# ruff: noqa: F811 - pytest resolves the imported engine fixture.

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, create_autospec
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from aiohttp import web
from sqlalchemy.exc import IntegrityError

from nora.access import IdentityAccess
from nora.agent.delivery_acts import DeliveryActs
from nora.agent.lineage import LineagePolicy
from nora.agent.relay import UNSENT, Relay
from nora.app.api import build_public_door
from nora.app.draft_send import DraftSender
from nora.conversation import SqlDrafts, approval_operations_route, drafts_route
from nora.conversation.app.drafts import Approvals
from nora.conversation.domain.drafts import (
    KEPT_FOR,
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
from nora.domain.lineage import PORTAL, message
from nora.domain.managed import room_scope_id
from nora.domain.models import PersonRef
from nora.domain.ports import SendResult
from nora.domain.room_hold import CURRENT_HOLD
from nora.engagement.slots import ConversationSlots
from nora.infra.sql.cognitive_graph_schema import FORGET_REQUEST, REGISTRY
from nora.infra.sql.schema import MESSAGES
from nora.memory import ActEnvelope
from nora.memory.app.acts import ActStore
from nora.obs.metrics import Metrics
from nora.people import AuthorityService, viewer_scopes
from nora.persons import Persons
from nora.platform.signal.send import SignalSender
from nora.policy import Conversation, Policy
from nora.testing.fakes import FakeAdapter
from nora.testing.grant_store import fake_access
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.records import FakeRecordStore, FakeRosterSource
from nora.testing.session_authority import FakeSessionAuthority
from tests.fakes import ANYBODY, asks_clearance
from tests.infra.test_item_registration import engine  # noqa: F401
from tests.test_doctrine_loader import write
from tests.web.outside_door import outside
from tests.web.test_intake_operations_v1 import _person

T0 = datetime(2026, 10, 5, 9, 0, tzinfo=UTC)
ADA, BEN, OLD_ADA = "generated-ada", "generated-ben", "generated-ada-before"
TOKENS = {who: f"synthetic-draft-token-{n}" for n, who in enumerate((ADA, BEN, OLD_ADA))}
UNIT, HERE, THERE = "generated-unit", "generated-here", "generated-there"
WORDS = "The generated dinner moves to eight"
#: What she had looked up for a draft: something said in the room it was asked in.
HEARD_HERE = [message("signal:generated-here").to_json()]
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
        #: Sends of the platform's own sender, in place of this one's.
        self.sender: Any = None
        self.held: dict[str, asyncio.Event] = {}
        self.arrived = asyncio.Event()

    async def send(self, target: Any, text: str, *args: Any, **kwargs: Any) -> SendResult:
        if self.dies:
            self.sent.append((target, text))
            raise asyncio.CancelledError
        if self.sender is not None:
            return await self.sender.send(target, text)
        if (held := self.held.get(target.conversation_id)) is not None:
            await held.wait()
        result = await super().send(target, text, *args, **kwargs)
        self.arrived.set()
        return replace(result, ok=False, uncertain=True) if self.unsure else result


class Slots(ConversationSlots):
    """This process's slots; a `busy` room is one a turn holds."""

    def __init__(self) -> None:
        super().__init__(maxlen=1, spawn=asyncio.ensure_future)
        self.busy: set[str] = set()
        self.lost = False  # whether a peer takes each room before anything is said there

    async def try_acquire(self, key: Any) -> Any:
        hold = None if key[1] in self.busy else await super().try_acquire(key)
        if hold is not None:
            hold.lost = self.lost
        return hold


class World:
    def __init__(self, engine: Any, tmp_path: Any) -> None:
        self.engine, self.now = engine, T0
        self.drafts = SqlDrafts(engine)
        self.platform, self.slots, self.records = Platform(), Slots(), FakeRecordStore()
        self.metrics = Metrics()
        self.access: Any = None
        self.label, self.location = f"Room {THERE}", False
        self.members(there={ADA, BEN})
        doctrine = tmp_path / "doctrine"
        doctrine.mkdir()
        write(doctrine, "constraints.md", name="guardrails", order=40,
              body="# Guardrails\nBe kind.")
        self.doctrine = DoctrineStore(doctrine, canary="CANARY-1", display_name="Nora",
                                      metrics=self.metrics)
        self.client: Any = None
        self.routes: Any = ()
        #: What an ordinary relay said, and how that turn ended.
        self.relayed: list[str] = []
        self.spoke = "sent"

    def clock(self) -> datetime:
        return self.now

    def members(self, *, there: set[str], merged: bool = False) -> None:
        rooms = tuple(Conversation(
            "signal", frozenset({room}), frozenset(people), primary_id=room, unit=UNIT,
            label=self.label if room == THERE else room,
            location=self.location if room == THERE else True,
        ) for room, people in ((HERE, {ADA, BEN}), (THERE, there)))
        self.policy = Policy(rooms, dm_persons=frozenset({ADA}), _primary=UNIT,
                             _by_id={("signal", r.primary_id): r for r in rooms})
        people = (ADA, BEN) if merged else (ADA, BEN, OLD_ADA)
        self.sending: Any = ANYBODY
        self.access = IdentityAccess.for_files(
            Persons({p: PersonRef(p, p.title()) for p in people},
                    {("signal", p): p for p in people},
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

        async def _speak(occasion: Any) -> str:
            self.relayed.append(occasion["text"])
            if self.spoke == "dies":
                raise ConnectionError("generated outage")
            return self.spoke

        return Relay(policy=self.policy, access=self.access, slots=self.slots, transport=_state,
                     sending=self.sending,
                     speak=_speak, occasion_for=lambda **asked: asked, drafts=self.drafts)

    async def say(self) -> None:
        """One look of the running Nora."""
        await DraftSender(
            drafts=self.drafts, relay=self.relay(), access=self, records=self.records,
            adapters={"signal": self.platform}, doctrine_store=self.doctrine, canary="CANARY-1",
            metrics=self.metrics, content_checks=True, clock=self.clock).send_approved()

    async def propose(self, asker: str = ADA, text: str = WORDS, room: str = THERE,
                      source: DraftRoom | None = None, message: int | None = None,
                      sources: Any = ()) -> Draft:
        return await self.drafts.add(NewDraft(
            asker, asker.title(), source or DraftRoom("signal", HERE), DraftRoom("signal", room),
            text, message, sources if sources is None else list(sources)), now=self.now)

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
    statements, grants = fake_access()
    topology = FakeTopologySource(
        rooms={room_scope_id("signal", room): (UNIT, False) for room in (HERE, THERE)},
        units={UNIT})
    authority = AuthorityService(bindings, statements, grants, topology)
    await statements.change(add=(_view(ADA, HERE), _view(ADA, THERE)), operation_id="op-seed")
    common: dict[str, Any] = {
        "drafts": world.drafts, "access": world, "clock": world.clock,
        "screen": lambda text: "leak" if SCREENED in text else None}
    world.routes = (drafts_route(
        **common, room_label=lambda _platform, room: f"Room {room}",
        viewer_access=functools.partial(viewer_scopes, topology=topology, authority=authority)),)
    world.client = await aiohttp_client(build_public_door(
        routes=world.routes,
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
    assert shown["platform"] == "signal"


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


async def test_a_draft_whose_room_is_lost_before_it_is_taken_is_said_at_a_later_look(
    world, caplog,
):
    draft = await world.propose()
    await world.approve(draft)
    world.slots.lost = True
    await world.say()
    assert world.heard() == [] and (await world.shown(draft))["state"] == "approved"
    assert "approved drafts unavailable" not in caplog.text  # a busy room, never a failure
    world.slots.lost = False
    await world.say()
    assert len(world.heard()) == 1 and (await world.shown(draft))["state"] == "sent"


async def test_a_draft_whose_room_is_lost_once_it_is_taken_ends_unsaid(world, monkeypatch):
    draft = await world.propose()
    await world.approve(draft)
    append = world.records.append

    async def stalls(**row: Any) -> int:
        CURRENT_HOLD.get().lost = True
        return await append(**row)

    monkeypatch.setattr(world.records, "append", stalls)
    await world.say()
    await world.say()
    shown = await world.shown(draft)
    assert world.heard() == []
    assert (shown["state"], shown["reason"]) == ("refused", "unreachable")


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
        return {**body, "when": None, "trace": None, "payload": body["payload"] and {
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
    shown = await world.shown(draft, BEN)
    assert (shown["room"], shown["platform"]) == (None, None)  # Ben may not view it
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


def _asks(world: World, there: tuple[str, ...], *, fail: bool = False) -> None:
    """The real question, with these accounts in the room the draft is for."""
    world.sending = asks_clearance(SimpleNamespace(access=world.access, rosters={
        "signal": FakeRosterSource(
            groups={THERE: tuple(frozenset({who}) for who in there)}, fail=fail)}),
        LineagePolicy.from_policy(world.policy, access=world.access))


async def test_an_approved_draft_is_asked_about_with_the_people_of_that_day(world):
    for there, state in (((ADA, BEN), "sent"), ((ADA, BEN, "generated-guest"), "refused")):
        draft = await world.propose(text=f"{WORDS} {state}", sources=HEARD_HERE)
        world.now += timedelta(hours=23)
        await world.approve(draft)
        _asks(world, there)
        await world.say()
        assert (await world.shown(draft))["state"] == state
    assert [text for _, text in world.heard()] == [f"{ADA.title()}: {WORDS} sent"]


async def test_a_draft_waits_while_nobody_can_tell_who_is_there(world):
    draft = await world.propose(sources=HEARD_HERE)
    await world.approve(draft)
    _asks(world, (ADA, BEN), fail=True)
    await world.say()
    assert world.heard() == [] and (await world.shown(draft))["state"] == "approved"
    _asks(world, (ADA, BEN))
    await world.say()
    assert (await world.shown(draft))["state"] == "sent"


async def test_a_draft_that_does_not_say_what_it_rests_on_is_not_sent(world):
    for sources, state in ((None, "refused"), ((), "sent")):
        draft = await world.propose(text=f"{WORDS} {state}", sources=sources)
        await world.approve(draft)
        _asks(world, (ADA, BEN))
        await world.say()
        assert (await world.shown(draft))["state"] == state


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
    world.slots.busy = {THERE}
    await world.say()
    assert (await world.shown(draft))["state"] == "approved"
    world.slots.busy = set()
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


async def test_a_send_the_platform_took_and_did_not_answer_is_not_a_refusal(
    world, aiohttp_server,
):
    took, answer = [], asyncio.Event()

    async def _rpc(request: web.Request) -> web.Response:
        took.append((await request.json())["params"]["message"])
        await answer.wait()
        return web.json_response({"result": {"timestamp": 1}})

    app = web.Application()
    app.router.add_post("/api/v1/rpc", _rpc)
    server = await aiohttp_server(app)
    world.platform.sender = SignalSender(str(server.make_url("")), timeout=0.3)
    draft = await world.propose()
    await world.approve(draft)
    await world.say()
    await world.say()
    answer.set()
    shown = await world.shown(draft)
    assert (shown["state"], shown["reason"]) == ("uncertain", None)
    assert (await world.approve(draft))["payload"]["reason"] == "draft_not_waiting"
    assert took == [f"{ADA.title()}: {WORDS}"]


async def test_a_send_whose_outcome_cannot_be_written_is_not_a_refusal(world):
    store = create_autospec(ActStore, instance=True, spec_set=True)
    store.reserve.return_value = True
    store.observe.side_effect = ConnectionError("generated outage")
    scope = SimpleNamespace(room_unit=lambda _platform, _room: UNIT,
                            person_id=AsyncMock(return_value=None))
    world.records.delivery_acts = DeliveryActs(ActEnvelope(store), scope, dict)
    draft = await world.propose()
    await world.approve(draft)
    await world.say()
    await world.say()
    assert len(world.heard()) == 1
    shown = await world.shown(draft)
    assert (shown["state"], shown["reason"]) == ("sent", None)  # the platform had said so


async def test_a_send_that_could_not_be_recorded_first_never_left(world, monkeypatch):
    async def _down(**_row: Any) -> Any:
        raise ConnectionError("generated outage")

    monkeypatch.setattr(world.records, "append", _down)
    draft = await world.propose()
    await world.approve(draft)
    await world.say()
    shown = await world.shown(draft)
    assert (shown["state"], shown["reason"]) == ("refused", "unreachable")
    assert world.heard() == []


async def test_no_room_waits_for_another(world):
    for n in range(12):
        await world.approve(await world.propose(text=f"Generated {n}"))
    other = await world.propose(room=HERE, source=DraftRoom("signal", THERE))
    await world.approve(other)
    world.slots.busy = {THERE}
    await world.say()
    assert world.heard() == [(HERE, f"{ADA.title()}: {WORDS}")]

    world.slots.busy = set()
    world.platform.held[THERE] = asyncio.Event()  # a platform that is slow for one room
    world.platform.arrived.clear()
    second = await world.propose(room=HERE, source=DraftRoom("signal", THERE))
    await world.approve(second)
    look = asyncio.create_task(world.say())
    async with asyncio.timeout(10):
        await world.platform.arrived.wait()
    assert len(world.heard()) == 2
    world.platform.held[THERE].set()
    await look
    assert sorted(text for room, text in world.heard() if room == THERE) == sorted(
        f"{ADA.title()}: Generated {n}" for n in range(12))


async def test_an_approval_is_taken_up_only_within_its_ten_minutes(world):
    draft = await world.propose()
    await world.approve(draft)
    assert await world.drafts.claim(draft.id, now=T0 + SENDS_WITHIN) is False
    assert await world.drafts.claim(
        draft.id, now=T0 + SENDS_WITHIN - timedelta(milliseconds=1)) is True


async def test_drafts_made_at_once_leave_one_waiting_wherever_they_were_asked(world):
    await asyncio.gather(*(
        world.propose(text=f"Generated {n}", source=DraftRoom(*asked))
        for n, asked in enumerate([("signal", HERE), (PORTAL, ADA)] * 4)))
    _, body = await world.ask("GET", "/v1/graph/drafts")
    states = [(item["state"], item["reason"]) for item in body["payload"]["items"]]
    assert sorted(states, key=str) == [("lapsed", "replaced")] * 7 + [("waiting", None)]
    await world.propose(BEN)  # another person's waits beside it
    (waiting,) = [item for item in (await world.ask("GET", "/v1/graph/drafts"))[1]["payload"][
        "items"] if item["state"] == "waiting"]
    async with world.engine.connect() as conn:
        with pytest.raises(IntegrityError):
            await conn.execute(sa.text(
                "INSERT INTO drafts (id, asker, said_as, source_platform, source_conversation_id,"
                " platform, conversation_id, body, made_at, open_until) SELECT gen_random_uuid(),"
                " asker, said_as, source_platform, source_conversation_id, platform,"
                " conversation_id, body, made_at, open_until FROM drafts WHERE id = :id"),
                {"id": UUID(waiting["id"])})


async def _relay(world: World, text: str = WORDS, room: str = THERE) -> str:
    return (await world.relay().send(
        room=room_handle(f"signal:{room}"), text=text, requester=PersonRef(ADA, ADA.title()),
        from_platform="signal", from_conversation_id=HERE))["status"]


@pytest.mark.parametrize("spoke", [UNSENT, "failed_policy"])
async def test_words_sent_from_the_chat_are_not_said_again_by_their_draft(world, spoke):
    draft, theirs = await world.propose(OLD_ADA), await world.propose(BEN)
    world.members(there={ADA, BEN}, merged=True)
    world.spoke = spoke
    assert await _relay(world) == "unavailable"
    world.spoke = "sent"
    assert await _relay(world, "Other generated words") == "ok"
    assert (await world.shown(draft))["state"] == "waiting"

    assert await _relay(world, f"  {WORDS.replace(' ', '  ')}") == "ok"
    shown = await world.shown(draft)
    assert (shown["state"], shown["reason"]) == ("lapsed", "said")
    assert (await world.approve(draft))["payload"]["reason"] == "draft_not_waiting"
    assert (await world.shown(theirs, BEN))["state"] == "waiting"

    approved = await world.propose()
    await world.approve(approved)
    assert await _relay(world) == "ok"
    assert (await world.shown(approved))["state"] == "sent"
    await world.say()
    assert world.heard() == []


@pytest.mark.parametrize("spoke", ["failed_error", "failed_timeout", "dies"])
async def test_a_chat_relay_that_may_have_happened_ends_its_draft_as_not_known(world, spoke):
    waiting, other = await world.propose(), await world.propose(text="Other words", room=HERE)
    world.spoke = spoke
    if spoke == "dies":
        with pytest.raises(ConnectionError):
            await _relay(world)
    else:
        assert await _relay(world) == "unavailable"
    assert (await world.shown(waiting))["state"] == "uncertain"
    assert (await world.approve(waiting))["payload"]["reason"] == "draft_not_waiting"
    assert (await world.shown(other))["state"] == "waiting"

    approved = await world.propose()
    await world.approve(approved)
    with contextlib.suppress(ConnectionError):
        await _relay(world)
    assert (await world.shown(approved))["state"] == "uncertain"
    await world.say()
    assert world.heard() == []


async def test_a_relay_that_went_is_told_so_when_its_draft_cannot_be_ended(world, monkeypatch):
    async def _down(*_asked: Any, **_more: Any) -> Any:
        raise ConnectionError("generated outage")

    monkeypatch.setattr(world.drafts, "said", _down)
    assert await _relay(world) == "ok"


async def test_an_ended_draft_is_kept_for_thirty_days_and_one_still_open_is_not_touched(world):
    ended = await world.propose()
    await world.approve(ended)
    await world.say()
    world.now = T0 + KEPT_FOR - timedelta(seconds=1)
    waiting = await world.propose()
    assert await world.drafts.prune_ended(now=world.now) == 0
    assert (await world.shown(ended))["state"] == "sent"
    world.now = T0 + KEPT_FOR
    assert await world.drafts.prune_ended(now=world.now) == 1
    assert await world.shown(ended) is None
    assert (await world.shown(waiting))["state"] == "waiting"


@pytest.mark.parametrize("how", ["forgotten", "taken back"])
async def test_a_waiting_draft_goes_with_the_message_that_asked_for_it(world, how):
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": f"generated-ask-{n}", "unit": UNIT, "kind": "item", "table_name": "messages"}
            for n in (1, 2)])
        message, other = [await conn.scalar(sa.insert(MESSAGES).values(
            platform="signal", conversation_id=HERE, conversation_type="group", sender_id=ADA,
            ts=n, body="Generated words", is_nora=0, unit=UNIT, graph_id=f"generated-ask-{n}",
        ).returning(MESSAGES.c.id)) for n in (1, 2)]
    draft = await world.propose(message=message)
    kept = await world.propose(BEN, message=other)
    ended = await world.propose(room=HERE, source=DraftRoom("signal", THERE), message=message)
    await world.approve(ended)
    await world.say()
    shown = await world.shown(draft)
    assert (shown["state"], shown["message"]) == ("waiting", None)  # not a line of the portal

    async with world.engine.begin() as conn:
        if how == "forgotten":
            await conn.execute(sa.insert(REGISTRY).values(
                id="forget-ask", unit=UNIT, kind="item", table_name="forget_request"))
            await conn.execute(sa.insert(FORGET_REQUEST).values(
                graph_id="forget-ask", unit=UNIT, author=ADA, delete_now=False,
                targets=["generated-ask-1"], asserted_at=T0))
        else:
            await conn.execute(sa.update(MESSAGES).where(
                MESSAGES.c.id == message).values(hidden_at=1))
    assert await world.shown(draft) is None
    assert (await world.approve(draft))["payload"]["reason"] == "no_such_draft"
    assert await world.drafts.approve(
        frozenset({ADA}), draft.id, approval_id=uuid4(), now=T0) is None
    await world.say()
    async with world.engine.connect() as conn:
        left = set(await conn.scalars(sa.text("SELECT id FROM drafts")))
    assert left == {kept.id, ended.id}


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
    world.now += KEPT_FOR
    await world.drafts.prune_ended(now=world.now)
    assert told == [draft_change(ADA)] * 7  # both removed


async def test_an_mcp_client_reads_no_draft_that_was_asked_for_in_private(
    world: World, aiohttp_client: Any,
) -> None:
    here = await world.propose()
    chat = await world.propose(text="Said in my chat", source=DraftRoom("portal", ADA))
    unseen = await world.propose(room="generated-lost")
    client = await outside(aiohttp_client, ADA, routes=world.routes, kinds=("intake.approval",))
    [told] = await client.items("/v1/graph/drafts")
    assert (told["id"], told["text"]) == (str(here.id), WORDS)
    assert "message" not in told and "message" in await world.shown(here)
    assert (await world.shown(chat))["text"] == "Said in my chat"
    for draft in (chat, unseen):
        _, body = await client.get(f"/v1/graph/drafts/{draft.id}")
        assert (body["outcome"], body["payload"]) == ("nothing_found", None)
    assert (await client.submit("intake", "approval", subject=str(here.id)))[0] == 404
