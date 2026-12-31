"""What somebody asks Nora in their portal room to say later is said there at that time, on real
Postgres: the real door, a portal turn, the graph clock and the fire path every plan goes through.
Generated placeholders."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.agent.before_sending import BeforeSending
from nora.agent.lineage import LineagePolicy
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
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import PassContext
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.obs.metrics import Metrics
from nora.platform.portal import PortalSurface
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.fakes import SinkSender
from tests.integration.portal_world import GROUP, PERSON, UNIT, Echo, portal_lines
from tests.integration.test_portal_turn_writes import (
    MINE,
    SOON,
    Acts,
    Web,
    _commit,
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
                world.engine, web.access, lineage, FakeQueryEmbedder(), None),
            BeforeSending(web.access, lineage, lambda platform, id_: Room(
                platform=platform, conversation_id=id_, roster_source=None,
                access=web.access)))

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
        "open", PLAN, delivery="choose_moment", trigger=AT, **fields)))
    assert answer["status"] == "ok", answer
    return answer["operations"][0]["id"]


async def direct(web: Web, effect: Effect | None) -> None:
    """Deny Ada a private chat, or with None take that back."""
    denied = Statement(
        Identity(PERSON), Action.DIRECT, unit_address(UNIT), Effect.DENY, authored())
    authority = web.access._authority
    changed = {"add": (denied,)} if effect is Effect.DENY else {"release": (denied,)}
    await authority._statements.change(operation_id=f"op-direct-{effect}", **changed)
    await authority.publish()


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
        context)
    assert not isinstance(idea, Refusal), idea

    result = await web.admission({(UNIT, MINE): MINE}).admit((idea,), context, set(cites))

    assert result.outcomes == (Refusal("not_asked_here", "delivery"),)


async def test_reflection_may_not_turn_what_was_asked_into_something_else(web):
    plan = await asked(web)
    said = next(iter(await web.cited(plan)))
    context = _pass("wake", MINE)
    other = parse_intention_operation(_operation(
        "revise", "Ask them about the fixture weekend", base=plan, delivery="choose_moment",
        trigger=PARSED, citations=[said]), context)

    result = await web.admission({(UNIT, MINE): MINE}).admit((other,), context, {plan, said})

    assert result.outcomes == (Refusal("not_asked_here", "delivery"),)


async def test_it_waits_while_a_private_chat_is_not_allowed_and_then_comes(web):
    await asked(web)
    await direct(web, Effect.DENY)
    fire = Fire(web, Speaks())

    assert await fire.look() == []
    assert fire.model.invocations == 0

    await direct(web, None)
    assert await fire.look(DUE + timedelta(minutes=10)) == [REMINDER]


async def test_a_permission_taken_away_while_she_writes_holds_her_words_back(web):
    await asked(web)
    fire = Fire(web, Speaks(first=lambda: direct(web, Effect.DENY)))

    assert await fire.look() == []
    assert fire.model.invocations == 1

    fire.model.first = None
    await direct(web, None)
    assert await fire.look(DUE + timedelta(minutes=10)) == [REMINDER]


async def test_a_permission_nobody_can_tell_is_no_permission_and_is_asked_again(web):
    await asked(web)

    async def outage() -> None:
        web.grants.down = not web.grants.down and not fire.model.invocations

    fire = Fire(web, Speaks(first=outage))
    assert await fire.look() == []
    web.grants.down = False
    assert await fire.look(DUE + timedelta(minutes=10)) == [REMINDER]


async def test_one_taken_back_while_she_writes_does_not_come(web):
    plan = await asked(web)
    said = next(iter(await web.cited(plan)))
    context = replace(_pass("called", MINE), asked=said)
    drop = parse_intention_operation({"op": "drop", "base": plan, "citations": [said]}, context)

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
    assert fire.model.invocations == 2


async def test_a_group_asked_for_from_a_private_chat_is_refused(web):
    group = room_handle(f"signal:{GROUP}")
    _, (answer,) = await web.say("Fixture tell the group tomorrow", Acts(_commit(
        "open", PLAN, rooms=[group], delivery="choose_moment", trigger=AT)))

    assert _refusal(answer)[0] == "scope_widening"
    assert await web.matters() == {}
    assert await Fire(web, Speaks()).look() == []


async def test_it_follows_its_person_when_two_identities_became_one(web):
    await asked(web)
    bindings, now = web.access._bindings, "fixture-person-linked"
    bindings.people[now] = replace(bindings.people[PERSON], person_id=now)
    bindings.aliases[PERSON] = now
    del bindings.people[PERSON]
    authority = web.access._authority
    await authority._statements.change(operation_id="op-linked", add=(Statement(
        Identity(now), Action.DIRECT, unit_address(UNIT), Effect.ALLOW, authored()),))
    await authority.publish()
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


async def claims(web: Web) -> list[tuple[str, int]]:
    async with web.world.engine.connect() as conn:
        return [tuple(row) for row in await conn.execute(sa.select(
            GRAPH_STIMULUS_CLAIM.c.state, GRAPH_STIMULUS_CLAIM.c.attempts))]


async def test_one_denied_for_good_waits_a_day_and_then_ends_once_with_its_reason(web):
    await asked(web)
    await direct(web, Effect.DENY)
    fire = Fire(web, Speaks())

    assert await fire.look(SOON + timedelta(hours=23)) == []
    assert await claims(web) == [("released", 0)]
    assert await fire.look(SOON + timedelta(hours=25)) == []
    assert await claims(web) == [("closed", 0)]
    async with web.world.engine.connect() as conn:
        said_nothing = sa.select(NORA_PASS_OUTPUT.c.silence_reason).where(
            NORA_PASS_OUTPUT.c.output_kind == "silence",
            NORA_PASS_OUTPUT.c["pass"].like("proactive:%"))
        assert list(await conn.scalars(said_nothing)) == ["room_not_allowed"]

    await direct(web, None)
    assert await fire.look(SOON + timedelta(days=21)) == []
    assert fire.model.invocations == 0


async def test_an_outage_of_more_than_ten_rounds_uses_up_no_attempt(web):
    await asked(web)
    fire = Fire(web, Speaks())
    web.grants.down = True

    for hour in range(12):
        assert await fire.look(DUE + timedelta(hours=hour)) == []
        assert await claims(web) == [("released", 0)]

    web.grants.down = False
    assert await fire.look(DUE + timedelta(hours=13)) == [REMINDER]
    assert fire.model.invocations == 1
