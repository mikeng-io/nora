"""The proactive occasion through the real graph, tool surface and settlement."""

import asyncio
import contextlib
import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.delivery_acts import DeliveryActs
from nora.agent.lineage import LineagePolicy
from nora.agent.registry import ToolRegistry
from nora.agent.tool_deps import (
    ConversationDeps,
    MemoryDeps,
    RuntimeDeps,
    SocialWebDeps,
    ToolCollaborators,
)
from nora.agent.whereis import Circle
from nora.app.graph_observe import graph_observe
from nora.app.proactive_fire import FireAgent, FireRoom, ProactiveFire
from nora.app.proactive_poller import ProactiveLanding, ProactivePoller
from nora.doctrine.loader import DoctrineStore
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import PRESENCE, ROW, Lineage, LineageEntry, message
from nora.domain.models import ConversationTarget
from nora.domain.ports import SendResult
from nora.domain.quote_window import QuoteWindow
from nora.domain.tag_trace import TagTrace
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_DEED,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    NORA_PASS_OUTPUT,
    REGISTRY,
)
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import RegistrationScope, serve_every_unit
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import FETCHED_PAGES, SOCIAL_ITEM_STATE
from nora.memory import ActAuthority, ActEnvelope, act_pass, record_pass_tool, wire
from nora.memory.adapters.act_store import recover_pass_stimuli
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.adapters.tools.intentions import _make_graph_commit
from nora.obs.metrics import Metrics
from nora.policy import Policy
from nora.subject import sandbox_as_of
from nora.testing import FakeRosterSource
from nora.testing.documents import FakeDocumentReaders
from nora.testing.query_embedder import FakeQueryEmbedder
from nora.testing.room_slots import FakeRoomSlots
from tests.builders import HONG_KONG
from tests.fakes import SinkSender, answering, asks_clearance
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_condition_matcher import _health
from tests.infra.test_condition_triggers import _TEXT
from tests.infra.test_condition_triggers import _schedule as _schedule_condition_trigger
from tests.infra.test_item_registration import _registration
from tests.infra.test_pass_leftovers import CONTEXT, opening, stimuli, wiring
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


def setup(scenario, runner, *, proactive=True, sender=None, now=NOW, room_slots=None, roster=None,
          circles=(), defer_tools=False, documents=None, index=None, fire_timeout=None,
          social_actions=None):
    def unbounded_timeout(_seconds: float):
        runner.fire_timeouts = getattr(runner, "fire_timeouts", 0) + 1
        return contextlib.nullcontext()

    async def immediate_wait_for(awaitable, **_kwargs):
        runner.settlement_waits = getattr(runner, "settlement_waits", 0) + 1
        return await awaitable

    clock = now if callable(now) else lambda: now
    rooms = tuple(replace(room, proactive=proactive) for room in scenario.policy.rooms())
    policy = Policy(rooms, _by_id={(room.platform, address): room
                                  for room in rooms for address in room.ids})
    scenario = replace(scenario, policy=policy)
    services, act_store = wiring(scenario, clock=clock)
    acts = ActEnvelope(act_store)
    scope, access = RegistrationScope(scenario.policy, scenario.persons), IdentityAccess(
        file_persons=scenario.persons, file_policy=scenario.policy)
    record_store = SqlRecordStore(scenario.engine, delivery_acts=DeliveryActs(
        acts, scope, services.revisions), direct_owner=access.direct_owner)
    claims, metrics = SqlProactiveClaims(scenario.engine), services.metrics
    sender, lineage = sender or SinkSender(), LineagePolicy.from_policy(
        scenario.policy, access=access, circles=circles)
    collabs = ToolCollaborators(
        memory=MemoryDeps(engagement_graph_retrieval=wire.graph_read_tools(
            scenario.engine, access, lineage, None, None,
            zone=HONG_KONG), intention_admission=services.admission),
        social_web=SocialWebDeps(social_actions=social_actions),
        conversation=ConversationDeps(documents=documents),
        runtime=RuntimeDeps(display_name="Nora", content_checks=False, unit_for=scope.room_unit))
    room = FireRoom(access, record_store, scenario.persons, QuoteWindow(
        record_store=record_store, metrics=metrics), None, scenario.policy,
        {sender.platform: sender}, {sender.platform: roster} if roster else {}, None, index)
    agent = FireAgent(runner, ToolRegistry(zone=HONG_KONG, collaborators=collabs), DoctrineStore(
        Path("nora/doctrine"), metrics=metrics), "fixture-canary", "Nora", 16, {}, defer_tools, 60,
        metrics, services.revisions, None, None, timeout=fire_timeout or unbounded_timeout,
        wait_for=immediate_wait_for)
    turn = ProactiveFire(room, agent, wire.pass_assembler(
        scenario.engine, access, lineage, FakeQueryEmbedder(), None, zone=HONG_KONG), claims, acts,
        wire.delivery_arbitration(scenario.engine, policy, access), clock,
        asks_clearance(room, lineage), zone=HONG_KONG)
    poller = ProactivePoller(
        claims, slots() if room_slots is None else room_slots,
        ProactiveLanding(scenario.policy, access, {sender.platform}), turn, clock,
        tick_seconds=1, timeout_seconds=4)
    return poller, sender, services


async def _rested(scenario):
    """End the rest of a failed reminder; the clock, and so what the turn is shown, stays."""
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).values(
            settled=GRAPH_STIMULUS_CLAIM.c.settled - timedelta(days=1)))


async def test_retrying_the_same_due_intention_renders_identical_bytes(scenario):
    class RetryOnce(ScriptedRunner):
        async def invoke(self, **call):
            if not self.calls:
                self.calls.append(call)
                raise RuntimeError("release the claim before any act")
            return await super().invoke(**call)

    await seed_due(scenario)
    await scenario.item("stable-basis", body="Generated room text")
    runner = RetryOnce(())
    poller, _, _ = setup(scenario, runner, defer_tools=True)
    await poller.poll()
    await _rested(scenario)
    await poller.poll()

    first, second = runner.calls
    assert first["ctx"].tag_id != second["ctx"].tag_id
    assert all(part in first["tag_message"] for part in (
        "<tool_catalogue ", "Generated room text", "<intention_due_now ", "[scheduled]",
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
    poller, _, _ = setup(scenario, runner)

    await poller.poll()

    [request] = runner.calls
    prompt = request["tag_message"]

    order = ("<members", "<lessons", "<profiles", "<intentions_and_situations",
             "<connected_records", "<presence", "<transcript",
             "Generated room text", "<clock", "<intention_due_now ",
             DUE.astimezone(HONG_KONG).isoformat(timespec="minutes"),
             "scheduled", "Generated claim body")
    offsets = []
    for part in order:
        offsets.append(prompt.index(part, offsets[-1] + 1 if offsets else 0))
    for block in ("<peer_card", "<notes", "<past_facts", "<peer_history"):
        assert block not in prompt
    assert prompt.rstrip().endswith("</intention_due_now>")
    assert prompt.count("<intentions_and_situations") == 1
    assert "<intentions_and_situations" in prompt
    assert len(re.findall(r"(?m)^\[scheduled\]", prompt)) == 1
    assert "[scheduled]" in prompt.split("<intention_due_now ", 1)[1]
    assert "Due intention" in prompt
    assert "Nobody called you" in prompt and "If nothing remains, stay silent" in prompt
    assert "<message_to_consider" not in prompt
    assert request["doctrine"].sha256


async def test_a_proactive_reply_cannot_quote_its_internal_due_basis(scenario):
    await seed_due(scenario)
    internal = "The generated ledger describes a completely fictional catalogue entry"
    await scenario.item("internal-witness", body="Generated evidence for the catalogue")
    await scenario.claim("internal-basis", content={"text": internal})
    await write_edge(scenario, "internal-basis", "internal-witness", "cites")
    await write_edge(scenario, "scheduled", "internal-basis", "rests_on")
    runner = ScriptedRunner((("message_send", {"text": internal}),))
    worker, sender, _ = setup(scenario, runner)

    await worker.poll()

    [request] = runner.calls
    assert "Do not share" in request["tag_message"] and internal in request["tag_message"]
    assert sender.sent == []
    [claim] = await claim_rows(scenario)
    [output] = (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
    assert (output["silence_reason"], claim["state"]) == ("egress_block", "closed")
    assert [row.cues for row in await stimuli(scenario)] == [["unresolved"]]


@pytest.mark.parametrize("owed", [{}, {"owed_to": OTHER}], ids=["nobody", "a private chat"])
async def test_no_dm_records_authorized_unit_silence_without_a_model_call(scenario, owed):
    """The settings list no private chat as a room, so it is no place for what is owed either."""
    scenario = replace(scenario, policy=Policy(tuple(
        room for room in scenario.policy.rooms() if room.primary_id != DM)))
    await seed_due(scenario, origin_room=None, **owed)
    runner = ScriptedRunner()
    poller, sender, _ = setup(scenario, runner)
    await poller.poll()
    [row] = await claim_rows(scenario)
    [output] = (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
    assert (output["unit"], output["authority_intention"], output["origin_room"],
            output["output_kind"], output["silence_reason"], output["pass"]) == (
        UNIT, "scheduled", None, "silence", "no_destination", row["pass_id"],
    )
    assert row["state"] == "closed"
    assert runner.calls == sender.sent == []
    await poller.poll()
    assert await claim_rows(scenario) == [row]


async def test_the_proactive_surface_cannot_open_another_intention(scenario):
    await seed_due(scenario)
    runner = ScriptedRunner((("graph_commit", {"operations": [opening()]}),))
    poller, _, _ = setup(scenario, runner)
    await poller.poll()
    [outcome] = runner.results
    assert outcome["operations"][0]["reason"] == "not_this_delivery"
    assert [row.cues for row in await stimuli(scenario)] == [["unresolved"]]
    assert set(await _rows(scenario.engine, INTENTION)) == {"scheduled"}


async def test_the_proactive_surface_moves_its_trigger_with_a_shown_item(scenario):
    await seed_due(scenario)
    await scenario.item("move-evidence")
    await scenario.claim("move-basis")
    await write_edge(scenario, "scheduled", "move-basis", "rests_on")
    await write_edge(scenario, "move-basis", "move-evidence", "cites")
    trigger = {"kind": "time", "at": "Sun 2099-11-01T12:00:00Z", "zone": "UTC"}
    move = opening(op="revise", base="scheduled", delivery="choose_moment",
                   trigger=trigger, citations=["move-evidence"])
    runner = ScriptedRunner((("graph_commit", {"operations": [move]}),))
    poller, _, _ = setup(scenario, runner)
    await poller.poll()
    assert runner.fire_timeouts == 1
    assert runner.settlement_waits == 1
    [outcome] = runner.results
    assert outcome["status"] == "ok", outcome
    intentions = await _rows(scenario.engine, INTENTION)
    [new] = [row for row in intentions.values() if row["replaces"] == "scheduled"]
    assert new["trigger"] == {**trigger, "at": "2099-11-01T12:00:00+00:00"}


@pytest.mark.parametrize("sends", [True, False], ids=["send", "silence"])
async def test_a_routed_proactive_pass_only_addresses_its_own_intention(scenario, sends):
    await seed_due(scenario)
    script = (("message_send", {"text": "Generated reminder"}),) if sends else ()
    runner = ScriptedRunner(script)
    poller, sender, _ = setup(scenario, runner)
    await poller.poll()
    await poller.poll()
    assert sender.texts == (["Generated reminder"] if sends else [])
    assert set(await _rows(scenario.engine, INTENTION)) == {"scheduled"}


async def test_due_turn_reads_only_shared_destination_and_rechecks_policy(scenario):
    from nora.app.documents_service import DocumentService
    from nora.engagement.documents_context import DocumentsContextReader
    from nora.testing import FakeDocumentStore, FakeMediaObjectStore
    from tests.unit.test_document_tools import _doc

    alias = "old-address"
    allowed = {ROOM, alias}
    rooms = tuple(replace(r, ids=r.ids | {alias}) if r.primary_id == ROOM else r
                  for r in scenario.policy.rooms())
    scenario.policy = Policy(rooms, _by_id={(r.platform, cid): r for r in rooms for cid in r.ids})
    store = FakeDocumentStore()
    readers = FakeDocumentReaders(kept={("signal", OTHER_ROOM)}, shared=lambda unit, room: (
        unit == UNIT and room[0] == "signal" and room[1] in allowed))

    def ids(platform, cid):
        return scenario.policy.conversation(platform, cid).ids

    service = DocumentService(
        readers=readers, store=store, records=None, media=FakeMediaObjectStore((), fail=False),
        media_window=1, room_ids=ids, is_person=answering(lambda p: p == PERSON),
    )
    index = DocumentsContextReader(store=store, room_ids=ids, clock=lambda: NOW,
                                   metrics=Metrics(), readers=readers, timeout=60)
    docs = [await service.publish(platform="signal", conversation_id=cid, person_id=PERSON,
                                  raw=_doc(title), written_by="tag")
            for cid, title in [(alias, "Shared itinerary"), (OTHER_ROOM, "Elsewhere")]]
    await seed_due(scenario)
    runner = ScriptedRunner(())
    poller, _, _ = setup(scenario, runner, documents=service, index=index)
    await poller.poll()
    [request] = runner.calls
    tools = {t.tool_name: t._tool_func for t in request["tools"]}
    assert {name for name in tools if name.startswith("document_")} == {
        "document_list", "document_read",
    }
    assert "Shared itinerary" in request["tag_message"]
    listing = await tools["document_list"]()
    assert listing["status"] == "ok"
    assert "Shared itinerary" in listing["index"] and "Elsewhere" not in listing["index"]
    read = tools["document_read"]
    key = str(docs[0].document_id)
    assert "Shared itinerary" in (await read(document_id=key))["text"]
    assert (await read(document_id=str(docs[1].document_id)))["status"] == "not_found"
    allowed.clear()
    assert (await read(document_id=key))["status"] == "unavailable"
    assert (await tools["document_list"]())["status"] == "unavailable"


async def test_the_proactive_surface_matches_the_pinned_signal_grant(scenario):
    await seed_due(scenario)
    runner = ScriptedRunner(())
    poller, _, _ = setup(scenario, runner)
    await poller.poll()
    [request] = runner.calls
    assert {tool.tool_name for tool in request["tools"]} == {
        "math_run",
        "file_fetch",
        "image_create",
        "member_list",
        "social_fetch",
        "social_search",
        "graph_commit",
        "transcript_read",
        "member_search",
        "media_fetch",
        "media_search",
        "message_send",
        "poll_create",
        "graph_read",
        "graph_search",
        "clock_read",
        "activity_read",
        "activity_query",
        "place_read",
        "room_list",
        "route_search",
        "routine_read",
        "place_list",
        "gif_search",
        "version_list",
        "version_read",
        "web_fetch",
        "web_search",
        "location_query",
        "location_read",
        "transcript_search",
    }


_SEND = ("message_send", {"text": "Generated reminder"})


#: Is in the other room alone, where location is on too.
ABSENT = "generated-absent"


def _group_with_roster(scenario, members, *, listed=frozenset({PERSON})):
    people_of = {ROOM: listed, OTHER_ROOM: frozenset({OTHER, ABSENT})}
    rooms = tuple(replace(room, persons=people_of[room.primary_id], location=True)
                  if room.primary_id in people_of else room for room in scenario.policy.rooms())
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


@pytest.mark.parametrize("basis", [
    pytest.param(message(f"signal:{OTHER_ROOM}"), id="other-room-speech"),
    pytest.param(LineageEntry(PRESENCE, ABSENT, None), id="place"),
])
@pytest.mark.parametrize("delivers", [True, False], ids=["allowed", "withheld"])
async def test_a_delivery_follows_the_live_room(scenario, basis, delivers):
    # OTHER alone heard in the other room where somebody was. An unlisted PERSON is told nothing.
    members = (OTHER,) if delivers else (OTHER, PERSON)
    scenario, roster = _group_with_roster(scenario, members, listed=frozenset({OTHER}))
    await seed_due(scenario, lineage=Lineage.of({ROW: (basis,)}).to_json())
    runner = ScriptedRunner((_SEND,))
    circle = Circle("fixture-circle", frozenset({OTHER, ABSENT}))
    worker, sender, _ = setup(scenario, runner, roster=roster, circles=(circle,))
    await _assert_delivery(scenario, worker, sender, runner,
                           ConversationTarget("signal", ROOM, "group"), delivers=delivers)


@pytest.mark.parametrize("mode", ["live", "restored"])
async def test_proactive_poll_never_picks_up_a_forgotten_intention(
    scenario, clean_pg_url, pg_template, mode,
):
    await seed_due(scenario, "forgotten-schedule")
    await seed_due(scenario, "retained-schedule")
    cut = await scenario.now()
    await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph, zone=HONG_KONG).forget(
        unit=UNIT, author=PERSON, targets=("forgotten-schedule",), at=NOW,
    )

    async def poll(target):
        runner = ScriptedRunner((_SEND,), (_SEND,))
        worker, sender, _ = setup(target, runner)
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
            restored = serve_every_unit(create_sql_engine(url))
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
            await SqlMemoryIntake(scenario.engine, _registration(), scenario.graph,
                                  zone=HONG_KONG).forget(
                unit=UNIT, author=PERSON, targets=("scheduled",), at=NOW,
            )
            return await super().invoke(**call)

    runner = ForgetBeforeSending((_SEND,))
    worker, sender, _ = setup(scenario, runner)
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
    poller, sender, _ = setup(scenario, runner, roster=roster)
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
    due = runner.calls[0]["tag_message"].split("<intention_due_now ", 1)[1]
    assert 'evidence_that_made_it_due="witness"' in due and "[witness]" in due


@pytest.mark.parametrize("withdrawn", [False, True])
async def test_a_post_withdrawn_after_it_fired_reaches_neither_the_model_nor_the_room(
    scenario, withdrawn,
):
    await intention(scenario, "waiting", origin_room=f"signal:{ROOM}",
                    delivery_mode="choose_moment", trigger={
        "kind": "condition", "form": "item_match",
        "value": {"family": "social", "about": PERSON, "kind": "post"}})
    await scenario.social("post", PERSON)
    async with scenario.engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            UNIT, "intention_due", "waiting", DUE, "condition_matcher", occurrence="post"))
        if withdrawn:
            await conn.execute(sa.insert(SOCIAL_ITEM_STATE).values(
                network="instagram", item_id="post", source_state="gone", recorded_at=DUE))
    runner = ScriptedRunner((_SEND,))
    scenario, roster = _group_with_roster(scenario, (PERSON,))
    poller, sender, _ = setup(scenario, runner, roster=roster)
    await poller.poll()
    assert (len(runner.calls), len(sender.sent)) == ((0, 0) if withdrawn else (1, 1))
    assert [row["state"] for row in await claim_rows(scenario)] == ["closed"]
    assert withdrawn or "Generated social item" in runner.calls[0]["tag_message"]


async def test_a_due_reminder_closes_by_its_recorded_delivery_and_cannot_be_claimed_again(scenario):
    scheduled = await seed_due(scenario, done_when={"own_delivery": True})
    runner = ScriptedRunner((_SEND,))
    worker, sender, _ = setup(scenario, runner)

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
    worker, sender, _ = setup(scenario, runner, proactive=False)
    await worker.poll()

    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"]) == ("closed", 0)
    assert len(runner.calls) == 1 and sender.sent == []
    assert not await _rows(scenario.engine, NORA_ACT)
    [output] = (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
    assert (output["output_kind"], output["silence_reason"], output["recheck_reason"],
            output["pass"]) == ("silence", "room_not_allowed", None, claim["pass_id"])


async def _unavailable_poll(scenario, worker):
    with refuse_count(scenario.engine, "SELECT intention.owed_to, intention.asserted_at"):
        await worker.poll()


async def test_an_unavailable_recheck_releases_without_sending_and_records_why(scenario):
    await seed_due(scenario)
    runner = ScriptedRunner((_SEND,))
    worker, sender, _ = setup(scenario, runner)

    await _unavailable_poll(scenario, worker)

    [claim] = await claim_rows(scenario)
    assert (claim["state"], claim["attempts"]) == ("released", 1)
    assert len(runner.calls) == 1 and sender.sent == []
    assert not await _rows(scenario.engine, NORA_ACT)
    [output] = (await _rows(scenario.engine, NORA_PASS_OUTPUT)).values()
    assert (output["output_kind"], output["silence_reason"], output["recheck_reason"],
            output["pass"]) == ("silence", "recheck_unavailable", "read_failed", claim["pass_id"])


async def test_a_released_recheck_can_deliver_once_on_a_later_poll(scenario):
    await seed_due(scenario)
    runner = ScriptedRunner((_SEND,), (_SEND,))
    worker, sender, _ = setup(scenario, runner)
    await _unavailable_poll(scenario, worker)
    [first] = await claim_rows(scenario)
    assert sender.sent == []

    await _rested(scenario)
    await worker.poll()
    [closed] = await claim_rows(scenario)
    assert (closed["state"], closed["attempts"]) == ("closed", 1)
    assert closed["pass_id"] != first["pass_id"]
    await worker.poll()
    assert len(runner.calls) == 2 and len(sender.sent) == 1
    assert await claim_rows(scenario) == [closed]


async def test_restart_recovery_releases_an_incomplete_recheck_without_counting_it(scenario):
    await seed_due(scenario)
    claims = SqlProactiveClaims(scenario.engine)
    [due] = await claims.due_intentions(NOW)
    claim = await claims.claim(due, NOW)
    assert claim is not None
    _, store = wiring(scenario)
    context = replace(CONTEXT, pass_id=claim.pass_id, occasion="proactive")
    authority = ActAuthority(UNIT, intention=due.intention, room=context.room, pass_context=context)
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
    worker, sender, _ = setup(scenario, calls, sender=UncertainSender())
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
    worker, sender, services = setup(scenario, runner, now=now, room_slots=room_slots)
    tool = _make_graph_commit(SimpleNamespace(
        intention_admission=services.admission, metrics=services.metrics,
    ))
    context = replace(CONTEXT, room=f"signal:{ROOM}", occasion="called", clock=AT)
    with act_pass(ActAuthority(UNIT, pass_context=context),
                  shown=frozenset({source, "shared-subject"})):
        answer = await tool([opening(
            delivery="choose_moment",
            trigger={"kind": "time", "at": f"{DUE:%a} {DUE.isoformat()}", "zone": "UTC"},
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

    await room_slots.release_and_dispatch(second_key)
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


async def test_a_proactive_timeout_leaves_one_urgent_stimulus(scenario):
    class Timeout(ScriptedRunner):
        async def invoke(self, **call):
            raise TimeoutError

    await seed_due(scenario)
    worker, _, _ = setup(scenario, Timeout())
    await worker.poll()
    assert [row.cues for row in await stimuli(scenario)] == [["unresolved"]]


@pytest.mark.parametrize("marker_failures", [
    [], [RuntimeError], [asyncio.CancelledError], [RuntimeError] * 3,
])
async def test_a_proactive_pass_that_lost_a_tool_record_never_leaves_a_whole_deed(
    scenario, monkeypatch, marker_failures,
):
    record_tool, record_lost_tool = ActEnvelope.record_tool, ActEnvelope.record_lost_tool

    async def unwritable(self, authority, ordinal, tool_use, *args, **kwargs):
        if tool_use["toolUseId"] == "lost-1":
            raise RuntimeError("receipt write failed")
        return await record_tool(self, authority, ordinal, tool_use, *args, **kwargs)

    failures = iter(marker_failures)

    async def flaky_marker(self, *args, **kwargs):
        if (failure := next(failures, None)) is not None:
            raise failure("marker write failed")
        return await record_lost_tool(self, *args, **kwargs)

    class LostReceipt(ScriptedRunner):
        async def invoke(self, **call):
            use = {"name": "web_search", "toolUseId": "lost-1", "input": {}}
            with contextlib.suppress(RuntimeError):
                await record_pass_tool(use, "ok", {})
            await record_pass_tool({**use, "toolUseId": "kept-1"}, "ok", {})
            return await super().invoke(**call)

    monkeypatch.setattr(ActEnvelope, "record_tool", unwritable)
    monkeypatch.setattr(ActEnvelope, "record_lost_tool", flaky_marker)
    await seed_due(scenario)
    worker, _, _ = setup(scenario, LostReceipt([]))
    await worker.poll()

    async def deeds():
        async with scenario.engine.connect() as conn:
            return (await conn.execute(sa.select(GRAPH_DEED.c.incomplete))).scalars().all()

    assert False not in await deeds()
    # Every marker write failed: recovery stores the marker before it folds the deed.
    async with scenario.engine.begin() as conn:
        await recover_pass_stimuli(conn, datetime.now(UTC) + timedelta(days=3650), None)
    assert await deeds() == [True]
