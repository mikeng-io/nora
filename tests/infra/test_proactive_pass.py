"""The proactive occasion through the real graph, tool surface and debrief."""

import contextlib
import json
import re
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import NAMESPACE_DNS, uuid5

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.delivery_acts import DeliveryActs
from nora.agent.lineage import LineagePolicy
from nora.agent.registry import ToolRegistry
from nora.agent.whereis import Circle
from nora.app.graph_observe import graph_observe
from nora.app.proactive_fire import FireAgent, FireRoom, ProactiveFire
from nora.app.proactive_poller import ProactiveLanding, ProactivePoller
from nora.doctrine.loader import DoctrineStore
from nora.domain.block_types import BLOCK_TYPES
from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry, message
from nora.domain.models import ConversationTarget
from nora.domain.ports import SendResult
from nora.domain.quote_window import QuoteWindow
from nora.domain.tag_trace import TagTrace
from nora.engagement.stages import graph_debrief
from nora.infra.sql import create_sql_engine
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import (
    DEBRIEF_OBLIGATION,
    EDGE,
    INTENTION,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    NORA_PASS_OUTPUT,
    REGISTRY,
)
from nora.infra.sql.item_registration import RegistrationScope
from nora.infra.sql.schema import FETCHED_PAGES
from nora.memory import ActAuthority, ActEnvelope, DebriefObligation, act_pass, wire
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.adapters.tools.intentions import _make_graph_commit
from nora.obs.metrics import Metrics
from nora.policy import Policy
from nora.subject import sandbox_as_of
from nora.testing import FakeRosterSource
from nora.testing.memory_index import FakeQueryEmbedder
from nora.testing.room_slots import FakeRoomSlots
from tests.fakes import SinkSender
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_condition_matcher import _health
from tests.infra.test_condition_triggers import _TEXT
from tests.infra.test_condition_triggers import _schedule as _schedule_condition_trigger
from tests.infra.test_graph_debrief import CONTEXT, opening, wiring
from tests.infra.test_item_registration import _registration
from tests.infra.test_proactive_claims import DUE, claim_rows, publish_due, seed_due, slots
from tests.infra.test_retrieval_scope import (
    AT,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    ROOM,
    UNIT,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention, refuse_count

NOW = DUE + timedelta(minutes=1)


class ScriptedRunner:
    model_id = "fixture-model"

    def __init__(self, *scripts):
        self.scripts = iter(scripts)
        self.calls = []
        self.results = []

    async def invoke(self, **call):
        self.calls.append(call)
        tools = {tool.tool_name: tool for tool in call["tools"]}
        for name, arguments in next(self.scripts):
            result = await tools[name]._tool_func(**arguments)
            self.results.append(result)
        ctx = call["ctx"]
        return "end_turn", "", TagTrace(
            ctx.tag_id, ctx.message.conversation_id, (), (), "silent", 0,
        )


def setup(
    scenario, runner, *answers, proactive=True, sender=None, now=NOW, room_slots=None,
    roster=None, circles=(), defer_tools=False,
):
    def unbounded_timeout(_seconds: float):
        runner.fire_timeouts = getattr(runner, "fire_timeouts", 0) + 1
        return contextlib.nullcontext()

    async def immediate_wait_for(awaitable, **_kwargs):
        runner.settlement_waits = getattr(runner, "settlement_waits", 0) + 1
        return await awaitable

    rooms = tuple(replace(room, proactive=proactive) for room in scenario.policy.rooms())
    policy = Policy(rooms, _by_id={(room.platform, address): room
                                  for room in rooms for address in room.ids})
    scenario = replace(scenario, policy=policy)
    debrief, act_store = wiring(scenario, *answers, clock=lambda: now)
    acts = ActEnvelope(act_store)
    scope = RegistrationScope(scenario.policy, scenario.persons)
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    audit = SqlRecordStore(
        scenario.engine, delivery_acts=DeliveryActs(acts, scope, debrief.revisions),
    )
    claims = SqlProactiveClaims(scenario.engine)
    sender = sender or SinkSender()
    metrics = debrief.metrics
    lineage = LineagePolicy.from_policy(scenario.policy, access=access, circles=circles)
    graph = wire.graph_read_tools(scenario.engine, access, lineage, None, None)
    registry = ToolRegistry(display_name="Nora", content_checks=False, unit_for=scope.room_unit,
                            engagement_graph_retrieval=graph, intention_admission=debrief.admission)
    room = FireRoom(
        access, audit, scenario.persons, QuoteWindow(audit=audit, metrics=metrics),
        None, scenario.policy, {sender.platform: sender},
        {sender.platform: roster} if roster is not None else {}, None,
    )
    agent = FireAgent(
        runner, registry, DoctrineStore(Path("nora/doctrine"), metrics=metrics),
        "fixture-canary", "Nora", 16, {}, defer_tools, 4, metrics, debrief.revisions, None, None,
        timeout=unbounded_timeout, wait_for=immediate_wait_for,
    )
    assembler = wire.pass_assembler(scenario.engine, access, lineage, FakeQueryEmbedder(), None)
    turn = ProactiveFire(room, agent, assembler, claims, acts, debrief,
                         wire.delivery_arbitration(scenario.engine, policy), lambda: now)
    landing = ProactiveLanding(scenario.policy, access, {sender.platform})
    shared_slots = slots() if room_slots is None else room_slots
    poller = ProactivePoller(claims, shared_slots, landing, turn, lambda: now,
                             tick_seconds=1, timeout_seconds=4)
    return poller, sender, debrief


async def test_retrying_the_same_due_intention_renders_identical_bytes(scenario):
    class RetryOnce(ScriptedRunner):
        async def invoke(self, **call):
            if not self.calls:
                self.calls.append(call)
                raise TimeoutError("release the claim before any act")
            return await super().invoke(**call)

    await seed_due(scenario)
    await scenario.item("stable-basis", body="Generated room text")
    runner = RetryOnce(())
    poller, _, _ = setup(scenario, runner, [], defer_tools=True)
    await poller.poll()
    await poller.poll()

    first, second = runner.calls
    assert first["ctx"].tag_id != second["ctx"].tag_id
    assert all(part in first["tag_message"] for part in (
        "<tool_catalogue ", "Generated room text", "<due ", "intention: scheduled |",
    ))

    def rendered(call):
        specs = [tool.tool_spec for tool in call["tools"]]
        assert specs
        return json.dumps([
            call["doctrine"].text, call["pre_fill"], call["tag_message"], specs,
        ], ensure_ascii=False).encode()

    assert rendered(first) == rendered(second)


async def test_the_prompt_pins_the_due_intention_and_its_basis_without_legacy_memory(scenario):
    await seed_due(scenario)
    await scenario.item("basis-item", body="Generated room text")
    await scenario.claim("basis-claim", content={"text": "Generated claim body"})
    await write_edge(scenario, "scheduled", "basis-claim", "rests_on")
    await write_edge(scenario, "basis-claim", "basis-item", "cites")
    runner = ScriptedRunner(())
    poller, _, _ = setup(scenario, runner, [])

    await poller.poll()

    [request] = runner.calls
    prompt = request["tag_message"]

    order = ("<members", "<lessons", "<profiles", "<standing", "<related",
             "<presence", "<transcript",
             "Generated room text", "<clock", "<due ", f"{DUE.astimezone():%Y-%m-%d %a %H:%M}",
             "scheduled", "Generated claim body")
    offsets = []
    for part in order:
        offsets.append(prompt.index(part, offsets[-1] + 1 if offsets else 0))
    for block in ("<peer_card", "<notes", "<past_facts", "<peer_history"):
        assert block not in prompt
    assert prompt.rstrip().endswith("</due>")
    assert prompt.count("<standing ") == 1
    assert BLOCK_TYPES["standing"].description in prompt
    assert len(re.findall(r"(?m)^intention: scheduled \|", prompt)) == 1
    assert "intention: scheduled |" in prompt.split("<due ", 1)[1]
    assert prompt.count("for all graph reads") == 1
    assert "Nobody called you" in prompt and "otherwise stay silent" in prompt
    assert "<tag_message" not in prompt
    assert request["doctrine"].sha256


async def test_a_proactive_reply_cannot_quote_its_internal_due_basis(scenario):
    await seed_due(scenario)
    internal = "The generated ledger describes a completely fictional catalogue entry"
    await scenario.item("internal-witness", body="Generated evidence for the catalogue")
    await scenario.claim("internal-basis", content={"text": internal})
    await write_edge(scenario, "internal-basis", "internal-witness", "cites")
    await write_edge(scenario, "scheduled", "internal-basis", "rests_on")
    runner = ScriptedRunner((("message_send", {"text": internal}),))
    worker, sender, debrief = setup(scenario, runner, [])

    await worker.poll()

    [request] = runner.calls
    assert "exposure=internal" in request["tag_message"] and internal in request["tag_message"]
    assert sender.sent == []
    [claim] = await claim_rows(scenario)
    [output] = (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
    assert (output["silence_reason"], claim["state"]) == ("egress_block", "closed")
    assert len(debrief.client.prompts) == 1


async def test_a_unit_scope_intention_lands_in_the_owed_to_persons_dm(scenario):
    await seed_due(scenario, origin_room=None, owed_to=OTHER)
    runner = ScriptedRunner(())
    poller, _, debrief = setup(scenario, runner, [])
    await poller.poll()
    [request] = runner.calls
    assert request["ctx"].message.target().conversation_id == DM
    assert request["ctx"].message.target().conversation_type == "dm"
    assert len(debrief.client.prompts) == 1


async def test_no_dm_records_authorized_unit_silence_without_a_model_call(scenario):
    await seed_due(scenario, origin_room=None)
    runner = ScriptedRunner()
    poller, sender, debrief = setup(scenario, runner)
    await poller.poll()
    [row] = await claim_rows(scenario)
    [output] = (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
    assert (output["unit"], output["authority_intention"], output["origin_room"],
            output["output_kind"], output["silence_reason"], output["pass"]) == (
        UNIT, "scheduled", None, "silence", "no_destination", row["pass_id"],
    )
    assert row["state"] == "closed"
    assert runner.calls == debrief.client.prompts == sender.sent == []
    assert not await _rows(scenario.engine, DEBRIEF_OBLIGATION)
    await poller.poll()
    assert await claim_rows(scenario) == [row]


async def test_the_proactive_surface_cannot_open_another_intention(scenario):
    await seed_due(scenario)
    runner = ScriptedRunner((("graph_commit", {"operations": [opening()]}),))
    poller, _, _ = setup(scenario, runner, [])
    await poller.poll()
    [outcome] = runner.results
    assert outcome["operations"][0]["reason"] == "not_this_delivery"
    assert set(await _rows(scenario.engine, INTENTION)) == {"scheduled"}


async def test_the_proactive_surface_moves_its_trigger_with_a_shown_item(scenario):
    await seed_due(scenario)
    await scenario.item("move-evidence")
    await scenario.claim("move-basis")
    await write_edge(scenario, "scheduled", "move-basis", "rests_on")
    await write_edge(scenario, "move-basis", "move-evidence", "cites")
    trigger = {"kind": "time", "at": "2099-11-01T12:00:00Z", "zone": "UTC"}
    move = opening(op="revise", base="scheduled", delivery="choose_moment",
                   trigger=trigger, citations=["move-evidence"])
    runner = ScriptedRunner((("graph_commit", {"operations": [move]}),))
    poller, _, _ = setup(scenario, runner, [])
    await poller.poll()
    assert runner.fire_timeouts == 1
    assert runner.settlement_waits == 1
    [outcome] = runner.results
    assert outcome["status"] == "ok", outcome
    intentions = await _rows(scenario.engine, INTENTION)
    [new] = [row for row in intentions.values() if row["replaces"] == "scheduled"]
    assert new["trigger"] == {**trigger, "at": "2099-11-01T12:00:00+00:00"}


@pytest.mark.parametrize("sends", [True, False], ids=["send", "silence"])
async def test_a_routed_proactive_pass_debriefs_once_and_refuses_its_open(scenario, sends):
    await seed_due(scenario)
    script = (("message_send", {"text": "Generated reminder"}),) if sends else ()
    runner = ScriptedRunner(script)
    poller, sender, debrief = setup(scenario, runner, [opening()])
    await poller.poll()
    await poller.poll()
    [prompt] = debrief.client.prompts
    assert f'"kind": "{"send_outcome" if sends else "silence"}"' in prompt
    assert 'delivered_intention="scheduled"' in prompt
    assert sender.texts == (["Generated reminder"] if sends else [])
    assert set(await _rows(scenario.engine, INTENTION)) == {"scheduled"}
    async with scenario.engine.connect() as conn:
        [row] = (await conn.execute(sa.select(DEBRIEF_OBLIGATION))).mappings().all()
        assert (row["state"], row["intention"], row["attempts"]) == ("settled", "scheduled", 1)


async def test_the_proactive_surface_matches_the_pinned_signal_grant(scenario):
    await seed_due(scenario)
    runner = ScriptedRunner(())
    poller, _, _ = setup(scenario, runner, [])
    await poller.poll()
    [request] = runner.calls
    assert {tool.tool_name for tool in request["tools"]} == {
        "math_run",
        "file_fetch",
        "parking_search",
        "image_create",
        "member_list",
        "instagram_read",
        "instagram_search",
        "graph_commit",
        "linkedin_read",
        "linkedin_search",
        "transcript_read",
        "member_search",
        "media_fetch",
        "media_search",
        "message_send",
        "graph_read",
        "graph_search",
        "clock_read",
        "activity_read",
        "parking_read",
        "place_read",
        "room_list",
        "route_search",
        "routine_read",
        "place_list",
        "gif_search",
        "transit_read",
        "version_list",
        "version_read",
        "weather_read",
        "web_fetch",
        "web_search",
        "location_query",
        "location_read",
        "transcript_search",
        "x_read",
        "x_search",
    }


async def test_the_rooms_pending_debrief_runs_before_the_proactive_pass(scenario):
    await seed_due(scenario)
    seen_at_start = []

    class ReadPending(ScriptedRunner):
        async def invoke(self, **call):
            seen_at_start.extend(debrief.client.prompts)
            return await super().invoke(**call)

    runner = ReadPending(())
    poller, _, debrief = setup(scenario, runner, [], [])
    pending = DebriefObligation(UNIT, f"signal:{ROOM}", "earlier-pass", "called", None,
                                DUE, None, None)
    assert await debrief.store.begin(pending)
    await poller.poll()
    first, second = debrief.client.prompts
    assert seen_at_start == [first]
    assert 'occasion="called"' in first
    assert 'occasion="proactive"' in second
    assert await debrief.store.take_oldest(UNIT, f"signal:{ROOM}") is None


@pytest.mark.parametrize("recorded", [True, False], ids=["silence-recorded", "failed-pass"])
async def test_restart_makes_only_completed_claims_ready_for_debrief(scenario, recorded):
    await seed_due(scenario)
    debrief, act_store = wiring(scenario, [], clock=lambda: NOW)
    claims = SqlProactiveClaims(scenario.engine)
    [due] = await claims.due_intentions(DUE)
    claim = await claims.claim(due, DUE)
    assert claim is not None
    room = f"signal:{ROOM}"
    obligation = DebriefObligation(UNIT, room, claim.pass_id, "proactive", due.intention,
                                   DUE, None, None)
    assert await claims.stage_debrief(claim, obligation)
    assert await debrief.store.take_oldest(UNIT, room) is None
    assert not await debrief.store.pending_retries(UNIT)

    if recorded:
        ctx = replace(CONTEXT, pass_id=claim.pass_id, occasion="proactive")
        await ActEnvelope(act_store).record_silence(ActAuthority(
            UNIT, intention=due.intention, room=ROOM, pass_context=ctx,
        ))
    await claims.recover(NOW, timedelta(seconds=30))
    await graph_debrief.retry(debrief, UNIT, "signal", ROOM)

    async with scenario.engine.connect() as conn:
        states = list(await conn.scalars(sa.select(DEBRIEF_OBLIGATION.c.state)))
    assert states == (["settled"] if recorded else [])
    assert len(debrief.client.prompts) == (1 if recorded else 0)

_SEND = ("message_send", {"text": "Generated reminder"})


def _group_with_roster(scenario, members, *, listed=frozenset({PERSON})):
    rooms = tuple(replace(room, persons=listed, location=True) if room.primary_id == ROOM
                  else room for room in scenario.policy.rooms())
    people = replace(scenario.persons, index={
        **scenario.persons.index,
        ("signal", PERSON): PERSON,
        ("signal", OTHER): OTHER,
    })
    groups = {ROOM: tuple(frozenset({member}) for member in members)} if members is not None else {}
    return replace(scenario, persons=people, policy=Policy(rooms)), FakeRosterSource(groups=groups)


async def _assert_delivery(scenario, worker, sender, runner, target, *, delivers):
    await worker.poll()
    [claim] = await claim_rows(scenario)
    assert claim["state"] == ("closed" if delivers else "released")
    assert sender.sent == ([(target, "Generated reminder")] if delivers else [])
    assert len(runner.calls) == int(delivers)


@pytest.mark.parametrize(("members", "listed", "delivers"), [
    pytest.param((PERSON, OTHER), {PERSON, OTHER}, False, id="excluded-listed"),
    pytest.param((PERSON, OTHER), {PERSON}, False, id="excluded-unlisted"),
    pytest.param(None, {PERSON}, False, id="unreadable"),
    pytest.param((), {PERSON}, False, id="empty"),
    pytest.param(("generated-nora-alias",), {PERSON}, False, id="only-nora"),
    pytest.param((PERSON, "generated-unknown"), {PERSON}, False, id="unnamed"),
    pytest.param((PERSON, "generated-nora-alias"), {PERSON}, True, id="nora-alias"),
])
async def test_a_delivery_is_withheld_from_an_excluded_person_in_the_room(
    scenario, members, listed, delivers,
):
    scenario, roster = _group_with_roster(scenario, members, listed=frozenset(listed))
    await seed_due(scenario, excluded_identities=[OTHER],
                   lineage=Lineage.of({ROW: (message(f"signal:{ROOM}"),)}).to_json())

    class AliasedSender(SinkSender):
        async def resolve_identity(self):
            return replace(await super().resolve_identity(),
                           aliases=frozenset({"generated-nora-alias"}))

    runner = ScriptedRunner((_SEND,))
    worker, sender, _ = setup(scenario, runner, [], roster=roster, sender=AliasedSender())
    await _assert_delivery(scenario, worker, sender, runner,
                           ConversationTarget("signal", ROOM, "group"), delivers=delivers)


@pytest.mark.parametrize("basis", [
    pytest.param(message(f"signal:{OTHER_ROOM}"), id="other-room-speech"),
    pytest.param(LineageEntry(PRESENCE, OTHER, None), id="place"),
])
@pytest.mark.parametrize("delivers", [True, False], ids=["allowed", "withheld"])
async def test_a_delivery_follows_the_live_room(scenario, basis, delivers):
    # Both rooms list OTHER. An unlisted PERSON in the destination changes the verdict.
    members = (OTHER,) if delivers else (OTHER, PERSON)
    scenario, roster = _group_with_roster(scenario, members, listed=frozenset({OTHER}))
    await seed_due(scenario, lineage=Lineage.of({ROW: (basis,)}).to_json())
    runner = ScriptedRunner((_SEND,))
    circle = Circle("fixture-circle", frozenset({OTHER}))
    worker, sender, _ = setup(scenario, runner, [], roster=roster, circles=(circle,))
    await _assert_delivery(scenario, worker, sender, runner,
                           ConversationTarget("signal", ROOM, "group"), delivers=delivers)


class _WhatsAppSender(SinkSender):
    platform = "whatsapp"


_WA_PHONE = str(10**10)
_WA_LID = str(10**13)


@pytest.mark.parametrize(("platform", "address", "account", "unknown"), [
    pytest.param("signal", DM, DM, str(uuid5(NAMESPACE_DNS, "fixture-unmapped")), id="signal"),
    pytest.param("whatsapp", f"{_WA_PHONE}@s.whatsapp.net", f"+{_WA_PHONE}",
                 f"{10**10 + 1}@s.whatsapp.net", id="whatsapp-phone"),
    pytest.param("whatsapp", f"{_WA_LID}@lid", _WA_LID, f"{10**13 + 1}@lid", id="whatsapp-lid"),
])
@pytest.mark.parametrize("case", ["excludes-other", "excludes-holder", "unresolved-address"])
async def test_a_delivery_to_a_dm_knows_who_is_there(
    scenario, platform, address, account, unknown, case,
):
    # Keep a known alias so landing identifies the unresolved primary address as a DM.
    destination = unknown if case == "unresolved-address" else address
    rooms = tuple(replace(room, platform=platform, primary_id=destination,
                          ids=frozenset({address, destination}), persons=frozenset())
                  if room.primary_id == DM else room for room in scenario.policy.rooms())
    people = replace(scenario.persons, index={(platform, account): OTHER})
    scenario = replace(scenario, persons=people, policy=Policy(rooms))
    await seed_due(scenario, origin_room=f"{platform}:{destination}", owed_to="nora", identities=[],
                   excluded_identities=[OTHER if case == "excludes-holder" else PERSON])

    roster = FakeRosterSource()
    runner = ScriptedRunner((_SEND,))
    adapter = _WhatsAppSender() if platform == "whatsapp" else SinkSender()
    worker, sender, _ = setup(scenario, runner, [], roster=roster, sender=adapter)
    await _assert_delivery(scenario, worker, sender, runner,
                           ConversationTarget(platform, destination, "dm"),
                           delivers=case == "excludes-other")
    assert roster.calls == []


@pytest.mark.parametrize("mode", ["live", "restored"])
async def test_proactive_poll_never_picks_up_a_forgotten_intention(
    scenario, clean_pg_url, pg_template, mode,
):
    await seed_due(scenario, "forgotten-schedule")
    await seed_due(scenario, "retained-schedule")
    cut = await scenario.now()
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph).forget(
        unit=UNIT, author=PERSON, targets=("forgotten-schedule",), at=NOW,
    )

    async def poll(target):
        runner = ScriptedRunner((_SEND,), (_SEND,))
        worker, sender, _ = setup(target, runner, [], [])
        await worker.poll()
        claims = await claim_rows(target)
        assert {row["graph_id"] for row in claims} == {"retained-schedule"}
        assert len(runner.calls) == len(sender.sent) == 1
        acts = (await _rows(target.engine, NORA_ACT)).values()
        assert {row["authority_intention"] for row in acts} == {"retained-schedule"}

    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _report):
            restored = create_sql_engine(url)
            try:
                await poll(replace(scenario, engine=restored))
            finally:
                await restored.dispose()
    else:
        await poll(scenario)


async def test_send_recheck_withholds_an_intention_forgotten_after_it_was_claimed(scenario):
    await seed_due(scenario)

    class ForgetBeforeSending(ScriptedRunner):
        async def invoke(self, **call):
            await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph).forget(
                unit=UNIT, author=PERSON, targets=("scheduled",), at=NOW,
            )
            return await super().invoke(**call)

    runner = ForgetBeforeSending((_SEND,))
    worker, sender, _ = setup(scenario, runner, [])
    await worker.poll()
    assert len(runner.calls) == 1 and not sender.sent
    assert not await _rows(scenario.engine, NORA_ACT)
    [output] = (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
    assert (output["output_kind"], output["silence_reason"]) == ("silence", "not_current")


@pytest.mark.parametrize("members", [None, ("generated-unknown",)], ids=["unreadable", "unnamed"])
async def test_observe_and_the_proactive_poller_deliver_a_condition_trigger_once(scenario, members):
    await _schedule_condition_trigger(scenario, origin_room=f"signal:{ROOM}")
    await _health(scenario.engine, "signal", "up", unit=UNIT)
    await scenario.item("witness", _TEXT, at=AT)
    runner = ScriptedRunner((_SEND,))
    scenario, roster = _group_with_roster(scenario, members)
    poller, sender, _ = setup(scenario, runner, [], roster=roster)
    observe = graph_observe(scenario.engine, lambda: AT, Metrics(), room_slots=FakeRoomSlots({}))

    await observe.tick()
    await poller.poll()
    await observe.tick()
    await poller.poll()

    [claim] = await claim_rows(scenario)
    assert (claim["graph_id"], claim["occurrence"], claim["state"]) == (
        "waiting", "witness", "closed",
    )
    assert len(sender.sent) == len(runner.calls) == 1
    due = runner.calls[0]["tag_message"].split("<due ", 1)[1]
    assert 'witness="witness"' in due and "item: witness |" in due


async def test_a_due_reminder_closes_by_its_recorded_delivery_and_cannot_be_claimed_again(scenario):
    scheduled = await seed_due(scenario, done_when={"own_delivery": True})
    runner = ScriptedRunner((_SEND,))
    worker, sender, _ = setup(scenario, runner, [])

    await worker.poll()
    [claim] = await claim_rows(scenario)
    assert claim["state"] == "closed"
    assert sender.texts == ["Generated reminder"]
    async with scenario.engine.connect() as conn:
        [act] = (await conn.execute(sa.select(NORA_ACT))).mappings().all()
        [outcome] = (await conn.execute(sa.select(NORA_ACT_OUTCOME))).mappings().all()
    assert (act["authority_intention"], act["trigger_id"]) == (scheduled, claim["pass_id"])
    assert outcome["act_id"] == act["id"] and outcome["verdict"] == "done"
    await wire.condition_matcher(scenario.engine).run_once()
    [ending] = (await _rows(scenario.engine, INTENTION)).values()
    assert (ending["state"], ending["ending"]) == ("ended", "achieved")
    async with scenario.engine.connect() as conn:
        assert (await conn.execute(sa.select(EDGE.c.src_id, EDGE.c.dst_id).where(
            EDGE.c.type == "closed_by",
        ))).all() == [(scheduled, outcome["graph_id"])]

    await worker.poll()
    assert await claim_rows(scenario) == [claim]
    assert len(runner.calls) == len(sender.sent) == 1


async def test_a_withhold_recheck_records_silence_and_closes_the_claim(scenario):
    await seed_due(scenario)
    runner = ScriptedRunner((_SEND,))
    worker, sender, debrief = setup(scenario, runner, [], proactive=False)
    await worker.poll()

    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"]) == ("closed", 0)
    assert len(runner.calls) == 1 and sender.sent == []
    assert not await _rows(scenario.engine, NORA_ACT)
    [output] = (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
    assert (output["output_kind"], output["silence_reason"], output["recheck_reason"],
            output["pass"]) == (
        "silence", "room_not_allowed", None, claim["pass_id"],
    )
    assert len(debrief.client.prompts) == 1


async def _unavailable_poll(scenario, worker):
    with refuse_count(scenario.engine, "SELECT intention.owed_to, intention.asserted_at"):
        await worker.poll()


async def test_an_unavailable_recheck_releases_without_sending_and_records_why(scenario):
    await seed_due(scenario)
    runner = ScriptedRunner((_SEND,))
    worker, sender, debrief = setup(scenario, runner)

    await _unavailable_poll(scenario, worker)

    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"]) == ("released", 1)
    assert len(runner.calls) == 1 and sender.sent == []
    assert not await _rows(scenario.engine, NORA_ACT)
    [output] = (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
    assert (output["output_kind"], output["silence_reason"], output["recheck_reason"],
            output["pass"]) == (
        "silence", "recheck_unavailable", "read_failed", claim["pass_id"],
    )
    assert debrief.client.prompts == []


async def test_a_released_recheck_can_deliver_once_on_a_later_poll(scenario):
    await seed_due(scenario)
    runner = ScriptedRunner((_SEND,), (_SEND,))
    worker, sender, _ = setup(scenario, runner, [])
    await _unavailable_poll(scenario, worker)
    [first] = await claim_rows(scenario)
    assert sender.sent == []

    await worker.poll()
    [closed] = await claim_rows(scenario)
    assert (closed["state"], closed["attempts"]) == ("closed", 1)
    assert closed["pass_id"] != first["pass_id"]
    await worker.poll()
    assert len(runner.calls) == 2 and len(sender.sent) == 1
    assert await claim_rows(scenario) == [closed]


async def test_three_unavailable_rechecks_park_and_discard_the_staged_debrief(scenario):
    await seed_due(scenario)
    runner = ScriptedRunner((_SEND,), (_SEND,), (_SEND,))
    worker, sender, debrief = setup(scenario, runner)
    for attempt, state in enumerate(("released", "released", "parked"), 1):
        await _unavailable_poll(scenario, worker)
        [claim] = await claim_rows(scenario)
        assert (claim["state"], claim["attempts"]) == (state, attempt)
    await worker.poll()

    assert len(runner.calls) == 3 and sender.sent == []
    assert await claim_rows(scenario) == [claim]
    async with scenario.engine.connect() as conn:
        obligations = await conn.scalars(sa.select(DEBRIEF_OBLIGATION.c.pass_id))
        assert obligations.all() == []
    assert debrief.client.prompts == []
    assert debrief.metrics.get("nora_proactive_stimulus_parked_total") == 1


async def test_restart_recovery_releases_an_incomplete_recheck_without_counting_it(scenario):
    await seed_due(scenario)
    claims = SqlProactiveClaims(scenario.engine)
    [due] = await claims.due_intentions(NOW)
    claim = await claims.claim(due, NOW)
    assert claim is not None
    _, store = wiring(scenario)
    context = replace(CONTEXT, pass_id=claim.pass_id, occasion="proactive")
    authority = ActAuthority(UNIT, intention=due.intention, room=ROOM, pass_context=context)
    await ActEnvelope(store).record_silence(
        authority, reason="recheck_unavailable", recheck_reason="unresolved_destination",
    )
    [output] = (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
    assert (output["pass"], output["recheck_reason"]) == (claim.pass_id, "unresolved_destination")

    expiry = timedelta(seconds=4)
    await claims.recover(NOW + expiry, expiry)

    [recovered] = await claim_rows(scenario)
    assert (recovered["state"], recovered["attempts"]) == ("released", 0)
    assert await claims.due_intentions(NOW + expiry) == (due,)


class UncertainSender(SinkSender):
    async def send(self, *args, **kwargs):
        await super().send(*args, **kwargs)
        return SendResult(ok=False, uncertain=True)


async def test_an_uncertain_proactive_send_cannot_be_repeated(scenario):
    scheduled = await seed_due(scenario, done_when={"own_delivery": True})
    calls = ScriptedRunner((_SEND,), (_SEND,))
    worker, sender, _ = setup(scenario, calls, [], sender=UncertainSender())
    await worker.poll()
    [claim] = await claim_rows(scenario)
    assert claim["state"] == "closed"
    await worker.poll()
    assert await claim_rows(scenario) == [claim]
    await wire.condition_matcher(scenario.engine).run_once()
    async with scenario.engine.connect() as conn:
        verdicts = list(await conn.scalars(sa.select(NORA_ACT_OUTCOME.c.verdict)))
    assert verdicts == ["uncertain"]
    assert len(sender.sent) == len(calls.calls) == 1
    assert (await _rows(scenario.engine, INTENTION))[scheduled]["state"] == "open"


async def test_a_multi_room_open_still_delivers_to_the_second_room_after_the_first(scenario):
    source = "generated-room-request"
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id=source, unit=UNIT, kind="item"))
        await conn.execute(sa.insert(FETCHED_PAGES).values(
            conversation_id=ROOM, url="https://example.test/fixture", blob_key="fixture",
            fetched_at=AT, expires_at=AT + timedelta(days=1), graph_id=source, unit=UNIT,
            origin_room=None, occurred_at=AT, asserted_at=AT,
        ))
    await intention(scenario, "shared-subject", origin_room=None)
    room_slots = slots()
    second_key = ("signal", OTHER_ROOM)
    room_slots.acquire(second_key)
    runner = ScriptedRunner((_SEND,), (_SEND,))
    now = await scenario.now() + timedelta(minutes=1)
    worker, sender, debrief = setup(scenario, runner, [], [], now=now, room_slots=room_slots)
    tool = _make_graph_commit(SimpleNamespace(
        intention_admission=debrief.admission, metrics=debrief.metrics,
    ))
    context = replace(CONTEXT, room=f"signal:{ROOM}", occasion="called")
    with act_pass(ActAuthority(UNIT, pass_context=context),
                  shown=frozenset({source, "shared-subject"})):
        answer = await tool([opening(
            delivery="choose_moment",
            trigger={"kind": "time", "at": DUE.isoformat(), "zone": "UTC"},
            rooms=[f"signal:{ROOM}", f"signal:{OTHER_ROOM}"],
            serves=["shared-subject"], citations=[source],
        )])
    [opened] = answer["operations"]
    assert opened["status"] == "admitted", opened
    first, second = opened["ids"]
    for intention_id in (first, second):
        await publish_due(scenario, intention_id)

    await worker.poll()
    await wire.condition_matcher(scenario.engine).run_once()
    assert (await _rows(scenario.engine, INTENTION))[first]["ending"] == "achieved"
    assert [row["graph_id"] for row in await claim_rows(scenario)] == [first]

    room_slots.release_and_dispatch(second_key)
    await worker.poll()
    await wire.condition_matcher(scenario.engine).run_once()
    assert (await _rows(scenario.engine, INTENTION))[second]["ending"] == "achieved"
    assert [target.conversation_id for target, _ in sender.sent] == [ROOM, OTHER_ROOM]


async def test_the_graph_clock_does_not_publish_a_future_delivery(scenario):
    await intention(
        scenario, "future-reminder", origin_room=f"signal:{ROOM}", delivery_mode="choose_moment",
        trigger={"kind": "time", "at": DUE.isoformat(), "zone": "UTC"},
    )
    claims = SqlProactiveClaims(scenario.engine)
    await wire.graph_clock(scenario.engine, lambda: DUE - timedelta(seconds=1)).run_once()
    assert await claims.due_intentions(DUE) == ()
    await wire.graph_clock(scenario.engine, lambda: DUE).run_once()
    [due] = await claims.due_intentions(DUE)
    assert (due.intention, due.eligible_at) == ("future-reminder", DUE)
