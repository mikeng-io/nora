"""What somebody asks Nora in their portal room to say later is said there at that time, on real
Postgres: the real door, a portal turn, the graph clock and the fire path every plan goes through.
Generated placeholders."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa

from nora.agent.before_sending import BeforeSending
from nora.agent.lineage import LineagePolicy
from nora.agent.relay import Relay
from nora.agent.room import Room
from nora.app.composition_proactive import build_proactive
from nora.app.proactive_fire import FireAgent, FireRoom
from nora.config import HeartbeatConfig
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    Statement,
    authored,
)
from nora.domain.identity import room_handle
from nora.domain.lineage import PORTAL
from nora.domain.quote_window import QuoteWindow
from nora.domain.resource_registry import unit_address
from nora.domain.ticks import tick_of_at
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS_CLAIM, NORA_PASS_OUTPUT
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.memory import wire as memory_wire
from nora.memory.adapters.graph_clock import SqlDueSchedules
from nora.memory.adapters.tools.draft_offer import may_draft
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import PassContext
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.obs.metrics import Metrics
from nora.platform.portal import PortalSurface
from nora.policy import Policy
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.builders import HONG_KONG
from tests.fakes import SinkSender
from tests.integration.portal_world import GROUP, OTHER, PERSON, UNIT, Echo, portal_lines
from tests.integration.test_portal_turn_writes import (
    HALL,
    HIDDEN,
    MINE,
    SOON,
    SUPPER,
    Acts,
    Web,
    _commit,
    _matter,
    _operation,
    _refusal,
)
from tests.integration.test_portal_turn_writes import web as web

pytestmark = pytest.mark.integration

DUE = SOON + timedelta(minutes=1)
PLAN, REMINDER = "Remind them to call the fixture dentist", "Fixture call the dentist now"
AT = {"kind": "time", "at": f"{SOON:%a} {SOON.isoformat()}", "zone": "UTC"}
PARSED = {**AT, "at": SOON.isoformat()}  # past the tool, which checks and drops the weekday


class Speaks(Echo):
    """Says the reminder, after `first` has happened while she was writing it."""

    model_id = "fixture-model"

    def __init__(self, first: Callable[[], Any] | None = None) -> None:
        super().__init__(texts=(REMINDER,))
        self.first = first

    async def invoke(self, **call):
        if self.first is not None:
            await self.first()
        return await super().invoke(**call)


class Fire:
    """The loop that brings what is due, as composition builds it, at a time of the test's."""

    def __init__(self, web: Web, model: Speaks, *, media_join: Any = None) -> None:
        world, self.now, self.signal = web.world, DUE, SinkSender()
        self.web, self.model, metrics = web, model, Metrics()
        nora = web.nora(Echo())
        store = world.record_store()
        world.engine.update_execution_options(item_registration=SqlItemRegistration(
            RegistrationScope(world.policy, world.persons),
            RuntimeRevisions({}, world.policy, world.persons)))
        lineage = LineagePolicy.from_policy(world.policy, access=web.access)
        self.poller = build_proactive(
            memory_wire, world.engine, HeartbeatConfig(), lambda: self.now,
            nora.runner._slots,
            FireRoom(web.access, store, world.persons,
                     QuoteWindow(record_store=store, metrics=metrics), None, world.policy,
                     {"signal": self.signal, PORTAL: PortalSurface()}, {}, None, None,
                     SqlTranscriptHistory(world.engine), media_join),
            FireAgent(model, nora.runner._engagement._tool_registry, world.doctrine,
                      world.cfg.doctrine.canary, "Nora", 16, {}, False, 60, metrics,
                      dict, None, None),
            memory_wire.pass_assembler(
                world.engine, web.access, lineage, FakeQueryEmbedder(), None, zone=HONG_KONG),
            BeforeSending(web.access, lineage, lambda platform, id_: Room(
                platform=platform, conversation_id=id_, roster_source=None,
                access=web.access)),
            zone=ZoneInfo(world.cfg.cognition.timezone))

    async def look(self, at: datetime = DUE) -> list[str]:
        """What stands in Ada's room by her own account after a look at `at`."""
        self.now = at
        await SqlDueSchedules(self.web.world.engine).publish_due(tick_of_at(at))
        await self.poller.poll()
        assert self.signal.texts == []  # to no account and to no group, whatever happens
        return [row["body"] for row in await portal_lines(self.web.world)
                if row["is_nora"] and row["body"] == REMINDER]


async def asked(web: Web, **fields: Any) -> str:
    """Ada asks for the reminder in the web app; the plan's id."""
    _, (answer,) = await web.say("Fixture remind me to call the dentist", Acts(_commit(
        "open", **{"content": PLAN, "delivery": "choose_moment", "trigger": AT, **fields})))
    assert answer["status"] == "ok", answer
    return answer["operations"][0]["id"]


async def direct(web: Web, effect: Effect | None) -> None:
    """Deny Ada a private chat, or with None take that back."""
    denied = Statement(
        Identity(PERSON), Action.DIRECT, unit_address(UNIT), Effect.DENY, authored())
    authority = web.access._authority
    changed = {"add": (denied,)} if effect is Effect.DENY else {"release": (denied,)}
    await authority._statements.change(operation_id=f"op-direct-{effect}", **changed)


async def test_it_arrives_there_when_it_is_due_once_and_no_group_is_told(web):
    plan = await asked(web)
    fire = Fire(web, Speaks())

    assert await fire.look(SOON - timedelta(minutes=5)) == []
    assert await fire.look() == [REMINDER]
    assert await fire.look(DUE + timedelta(hours=1)) == [REMINDER]

    assert fire.model.invocations == 1 and PLAN in fire.model.shown[0]["prompt"]
    assert "Fixture remind me to call the dentist" in fire.model.shown[0]["prompt"]
    line = (await portal_lines(web.world))[-1]
    assert (line["direct_owner"], line["delivery_status"], line["unit"]) == (PERSON, "sent", UNIT)
    assert (await web.matters())[plan]["origin_room"] == MINE
    assert await web.shown_in(GROUP, plan, line["graph_id"]) == set()
    told = await web.group_turn()
    assert REMINDER not in told and PLAN not in told


async def test_one_that_does_not_cite_who_asked_is_refused_and_nora_is_told_how(web):
    said, (answer,) = await web.say("Fixture good morning", Acts(_commit(
        "open", PLAN, cite=False, delivery="choose_moment", trigger=AT)))

    reason, note = _refusal(answer)
    assert reason == "missing_evidence" and said[:3] in note
    assert await web.matters() == {}


def _pass(occasion: str, room: str) -> PassContext:
    return PassContext(UNIT, room, room == MINE, occasion, "fixture", f"pass:{occasion}",
                       *[""] * 8)


@pytest.mark.parametrize(("occasion", "room"), [("wake", MINE), ("called", f"signal:{GROUP}")])
async def test_an_idea_of_her_own_starts_no_private_message(web, occasion, room):
    """Whatever it cites: thinking over the chat is not being asked, and nor is a group's word."""
    said, _ = await web.say("Fixture the dentist called", Acts())
    cites = [said] if room == MINE else [f"line:{GROUP}"]
    context = _pass(occasion, room)
    idea = parse_intention_operation(_operation(
        "open", PLAN, delivery="choose_moment", trigger=PARSED, citations=cites, rooms=[MINE]),
        context, zone=HONG_KONG)
    assert not isinstance(idea, Refusal), idea

    result = await web.admission({(UNIT, MINE): MINE}).admit((idea,), context, set(cites))

    assert result.outcomes == (Refusal("not_asked_here", "delivery"),)


async def test_reflection_may_not_turn_what_was_asked_into_something_else(web):
    plan = await asked(web)
    said = next(iter(await web.cited(plan)))
    context = _pass("wake", MINE)
    other = parse_intention_operation(_operation(
        "revise", "Ask them about the fixture weekend", base=plan, delivery="choose_moment",
        trigger=PARSED, citations=[said]), context, zone=HONG_KONG)

    result = await web.admission({(UNIT, MINE): MINE}).admit((other,), context, {plan, said})

    assert result.outcomes == (Refusal("not_asked_here", "delivery"),)


async def claims(web: Web) -> list[tuple[str, int]]:
    """Every time the reminder came due: how its claim stands, and its failed tries."""
    c = GRAPH_STIMULUS_CLAIM.c
    async with web.world.engine.connect() as conn:
        return [tuple(row) for row in await conn.execute(
            sa.select(c.state, c.attempts).order_by(c.occurrence))]


async def silences(web: Web) -> list[str]:
    out = NORA_PASS_OUTPUT.c
    async with web.world.engine.connect() as conn:
        return list(await conn.scalars(sa.select(out.silence_reason).where(
            out.output_kind == "silence", out["pass"].like("proactive:%"))))


async def test_without_the_permission_it_ends_unsaid_before_anything_is_read(web):
    await asked(web)
    await direct(web, Effect.DENY)
    fire = Fire(web, Speaks())

    assert await fire.look() == []
    assert (await claims(web), await silences(web)) == ([("closed", 0)], ["room_not_allowed"])

    await direct(web, None)
    assert await fire.look(DUE + timedelta(hours=1)) == []
    assert fire.model.invocations == 0


async def test_a_permission_taken_away_while_she_writes_ends_it_unsaid(web):
    await asked(web)
    fire = Fire(web, Speaks(first=lambda: direct(web, Effect.DENY)))

    assert await fire.look() == []
    assert fire.model.invocations == 1
    assert (await claims(web), await silences(web)) == ([("closed", 0)], ["room_not_allowed"])


async def test_one_that_repeats_comes_again_after_a_day_without_the_permission(web):
    await asked(web, trigger={**AT, "recurrence": {"every": "daily", "count": 3}})
    await direct(web, Effect.DENY)
    fire = Fire(web, Speaks())
    assert await fire.look() == []

    await direct(web, None)
    assert await fire.look(DUE + timedelta(days=1)) == [REMINDER]
    assert await claims(web) == [("closed", 0), ("closed", 0)]


async def test_an_unreadable_permission_is_tried_with_growing_pauses_and_never_ends_it(web):
    await asked(web)
    fire = Fire(web, Speaks())
    web.grants.down = True

    for tries in range(1, 11):
        assert await fire.look(DUE + timedelta(minutes=2 ** (tries - 1) - 1)) == []
        assert await claims(web) == [("released" if tries < 10 else "parked", tries)]

    assert fire.model.invocations == 0


@pytest.mark.parametrize("while_she_writes", [False, True])
async def test_after_a_short_outage_of_the_permission_it_comes(web, while_she_writes):
    await asked(web)

    async def outage() -> None:
        web.grants.down = True

    fire = Fire(web, Speaks(first=outage if while_she_writes else None))
    web.grants.down = not while_she_writes
    assert await fire.look() == []
    assert await claims(web) == [("released", 1)]

    web.grants.down, fire.model.first = False, None
    assert await fire.look(DUE + timedelta(minutes=10)) == [REMINDER]


async def test_one_taken_back_while_she_writes_does_not_come(web):
    plan = await asked(web)
    said = next(iter(await web.cited(plan)))
    context = replace(_pass("called", MINE), asked=said)
    drop = parse_intention_operation({"op": "drop", "base": plan, "citations": [said]}, context,
                                     zone=HONG_KONG)

    async def taken_back() -> None:
        (outcome,) = (await web.admission().admit((drop,), context, {plan, said})).outcomes
        assert not isinstance(outcome, Refusal), outcome

    fire = Fire(web, Speaks(first=taken_back))
    assert await fire.look() == []
    assert fire.model.invocations == 1


async def test_a_second_try_after_it_was_said_says_nothing(web):
    """As after a process that died between her line and the end of its claim."""
    await asked(web)
    fire = Fire(web, Speaks())
    assert await fire.look() == [REMINDER]
    async with web.world.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).values(state="released", attempts=0))

    assert await fire.look(DUE + timedelta(hours=1)) == [REMINDER]
    assert fire.model.invocations == 1


async def test_it_follows_its_person_when_two_identities_became_one(web):
    await asked(web)
    bindings, now = web.access._bindings, "fixture-person-linked"
    bindings.people[now] = replace(bindings.people[PERSON], person_id=now)
    bindings.aliases[PERSON] = now
    del bindings.people[PERSON]
    authority = web.access._authority
    await authority._statements.change(operation_id="op-linked", add=(Statement(
        Identity(now), Action.DIRECT, unit_address(UNIT), Effect.ALLOW, authored()),))
    web.world.access = lambda: web.access  # her line's owner, by the same people

    await Fire(web, Speaks()).look()

    said = [row for row in await portal_lines(web.world, now) if row["is_nora"]]
    assert [(row["body"], row["direct_owner"]) for row in said] == [(REMINDER, now)]


async def test_what_a_picture_in_the_chat_showed_is_told_to_the_pass(web):
    class Join:
        async def enrich(self, rows, *, path, chat):
            assert (path, chat) == ("proactive", (PORTAL, PERSON))
            return tuple(replace(row, body=f"{row.body} [a fixture letter]") for row in rows)

    await asked(web)
    fire = Fire(web, Speaks(), media_join=Join())

    assert await fire.look() == [REMINDER]
    assert "call the dentist [a fixture letter]" in fire.model.shown[0]["prompt"]


THERE, HERE = room_handle(f"signal:{GROUP}"), room_handle(MINE)
UNSEEN, NOWHERE = room_handle(f"signal:{HIDDEN}"), room_handle("signal:fixture-nowhere")
ANSWERED = {"form": "identity_event", "value": {
    "identity_id": PERSON, "platform": "signal", "room": THERE}}


@pytest.mark.parametrize("named", [
    {"content": f"Tell the dinner group ({THERE}) about the table"},
    {"drop_when": {"form": "untyped", "value": f"Somebody said it in {THERE}"}},
    {"condition": {"form": "untyped", "value": f"It is said in {THERE}"}},
    {"condition": ANSWERED},
    {"rooms": [THERE]},
    *({field: {"form": "identity_event", "value": {
        "identity_id": PERSON, "platform": PORTAL, "room": HERE, **beside}}}
      for field in ("condition", "drop_when")
      for beside in ({"equals": THERE}, {"beside": {"also": [THERE]}}, {THERE: "said"})),
])
@pytest.mark.parametrize("drafts", [True, False])
async def test_a_plan_from_here_that_names_another_chat_is_refused(web, named, drafts):
    """What is planned here never comes there, so Nora learns it before she promises it."""
    if drafts:
        web.tools["relay"] = drafting(web)
    fields = {"content": PLAN, "delivery": "choose_moment", "trigger": AT, **named}
    _, (answer,) = await web.say(
        "Fixture tell the dinner group at six", Acts(_commit("open", **fields)))

    reason, note = _refusal(answer)
    assert reason == "names_another_chat"
    assert "arrives in this private chat only" in note
    assert "do not plan it" in note and "without the room" in note
    assert ("draft_create" in note) is drafts
    assert await web.matters() == {}


def drafting(web: Web) -> Relay:
    """The real gates of a draft, over the rooms of this world, each with a name."""
    policy = web.world.policy
    rooms = tuple(replace(room, label=f"Fixture {room.primary_id}") for room in policy.rooms())
    named = Policy(rooms, dm_persons=frozenset({PERSON, OTHER}), _primary=UNIT,
                   _by_id={(room.platform, room.primary_id): room for room in rooms})
    return Relay(policy=named, access=web.access, sending=None, transport=None, drafts=object())


@pytest.mark.parametrize(("room", "offered"), [
    (GROUP, True), (HALL, False), (HIDDEN, False), ("fixture-nowhere", False)])
@pytest.mark.parametrize("field", ["content", "rooms", "condition"])
async def test_a_draft_is_offered_only_for_a_chat_they_may_speak_in(web, room, offered, field):
    """In the hall they may only read, the hidden room they do not see, and the last is none."""
    web.tools["relay"] = drafting(web)
    named = room_handle(f"signal:{room}")
    given = {"content": f"Tell {named}", "rooms": [named], "condition": {
        "form": "identity_event",
        "value": {"identity_id": PERSON, "platform": "signal", "room": named}}}[field]
    _, (answer,) = await web.say("Fixture tell them at six", Acts(_commit("open", **{
        "content": PLAN, "delivery": "choose_moment", "trigger": AT, field: given})))

    reason, note = _refusal(answer)
    assert reason == "names_another_chat"
    assert ("draft_create" in note, "offer" in note) == (offered, offered)
    assert ("nor prepare a message" in note) is not offered


@pytest.mark.parametrize(("turn", "offered"), [
    ({}, True), ({"relay_turn": True}, False), ({"grant": frozenset({"graph_commit"})}, False),
    ({"grant": frozenset({"draft_create"})}, True)])
async def test_a_turn_without_the_tool_offers_no_draft(web, turn, offered):
    deps = SimpleNamespace(**{
        "relay": drafting(web), "relay_turn": False, "grant": None, "relay_platform": PORTAL,
        "conversation_id": PERSON, "relay_requester": SimpleNamespace(person_id=PERSON), **turn})
    assert await may_draft(deps, {"content": f"Tell {THERE}"}) is offered


def _said_there(room: str, **more: Any) -> dict[str, Any]:
    return {"form": "identity_event", "value": {
        "identity_id": OTHER, "platform": "signal", "room": room, **more}}


@pytest.mark.parametrize("named", [
    lambda room: {"delivery": "choose_moment", "trigger": AT, "condition": _said_there(room)},
    lambda room: {"delivery": "choose_moment", "trigger": AT, "drop_when": _said_there(room)},
    lambda room: {"delivery": "choose_moment", "trigger": AT, "rooms": [room]},
    lambda room: {"delivery": "choose_moment",
                  "trigger": {"kind": "condition", **_said_there(room, text="Fixture yes")}},
    lambda room: {"condition": _said_there(room)},
    lambda room: {"drop_when": _said_there(room)},
], ids=["condition", "drop_when", "rooms", "trigger", "passing", "passing drop_when"])
@pytest.mark.parametrize("matter", ["own", "group"])
async def test_a_chat_they_do_not_see_is_refused_as_one_that_is_not(web, named, matter):
    """Nobody learns from a refusal that a chat exists."""
    web.tools["relay"] = drafting(web)
    more, steps = {"op": "open"}, ()
    if matter == "group":
        key = await _matter(web, GROUP, delivery_mode="choose_moment", trigger=PARSED)
        more, steps = {"op": "revise", "base": key}, (("graph_read", {"id": key}),)
    answers = []
    for room in (UNSEEN, NOWHERE):
        fields = {**more, "content": SUPPER, **named(room)}
        _, (*_, answer) = await web.say(
            "Fixture when they say yes", Acts(*steps, _commit(**fields)))
        answers.append(answer)

    assert answers[0] == answers[1]
    assert answers[0]["status"] == "refused"


async def test_a_chat_they_see_may_still_say_when_to_speak(web):
    """A trigger is when, not where; the answer comes here."""
    when = _said_there(room_handle(f"signal:{HALL}"), text="Fixture yes")
    _, (answer,) = await web.say("Fixture tell me when they say yes there", Acts(_commit(
        "open", PLAN, delivery="choose_moment", trigger={"kind": "condition", **when})))
    assert answer["status"] == "ok", answer


async def test_a_reminder_of_what_a_group_said_is_planned_without_naming_its_chat(web):
    await asked(web, content="Remind them what the dinner group agreed")
    assert await Fire(web, Speaks()).look() == [REMINDER]


async def test_a_plan_from_here_may_name_this_chat(web):
    await asked(web, content=f"Remind them in {HERE} to call the fixture dentist")
    assert await Fire(web, Speaks()).look() == [REMINDER]


async def test_a_plan_changed_to_name_another_chat_is_refused(web):
    plan = await asked(web)
    _, (_, answer) = await web.say("Fixture tell the group instead", Acts(
        ("graph_read", {"id": plan}), _commit(
            "revise", f"Tell {THERE} to call", base=plan, delivery="choose_moment",
            trigger=AT)))

    assert _refusal(answer)[0] == "names_another_chat"
    assert (await web.matters())[plan]["state"] == "open"


async def test_what_waits_until_it_comes_up_here_may_name_another_chat(web):
    """It promises no message."""
    _, (answer,) = await web.say("Fixture I asked the group", Acts(_commit(
        "open", f"Ask what {THERE} answered")))
    assert answer["status"] == "ok", answer


async def test_a_groups_own_plan_may_name_another_chat(web):
    """Moved from here it stays the group's, and one the group asks for is as before."""
    other = room_handle(f"signal:{HALL}")
    words = f"Tell them what {other} decided"
    key = await _matter(web, GROUP, delivery_mode="choose_moment", trigger=PARSED, content=words)
    _, (_, moved) = await web.say("Fixture move it", Acts(("graph_read", {"id": key}), _commit(
        "revise", words, base=key, delivery="choose_moment", trigger=AT)))
    assert moved["status"] == "ok", moved

    context, line = _pass("called", f"signal:{GROUP}"), f"line:{GROUP}"
    own = parse_intention_operation(_operation(
        "open", words, delivery="choose_moment", trigger=PARSED, citations=[line]), context,
        zone=HONG_KONG)
    (outcome,) = (await web.admission().admit((own,), context, {line})).outcomes
    assert not isinstance(outcome, Refusal), outcome
