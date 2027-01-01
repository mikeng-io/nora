"""Exercise the wake tool surface, bounds and lesson evidence."""

import json
import re
from datetime import timedelta
from pathlib import Path

import pytest

from nora.agent.egress import LeakGuard
from nora.app.wake_rooms import WakeRoomSlots
from nora.doctrine.loader import Doctrine
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.models import NormalizedMessage
from nora.domain.prompt import HKT
from nora.infra.sql.cognitive_graph_store import GraphWriteError, SqlCognitiveGraph
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.record_store import SqlRecordStore
from nora.instructions.dreamer import DreamerInstructions
from nora.memory import ActRefused, WakeClaim, WakeClosed, WakeFailed, declare_act, wire
from nora.memory.adapters.admission_rows import SqlAdmissionRows
from nora.memory.adapters.admission_store import SqlAdmissionStore
from nora.memory.app.act_scope import active_act_authority
from nora.memory.app.admission import AdmissionService
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.obs.metrics import Metrics
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.test_graph_propose import claim_payload
from tests.infra.test_pass_leftovers import opening
from tests.infra.test_proactive_claims import claim_rows
from tests.infra.test_retrieval_scope import (
    AT,
    PERSON,
    ROOM,
    UNIT,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_room_busy import KEY, SUBJECT, service, slots
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_claims import GROUP, ORIGIN, POLICY, claim_store, stimulus
from tests.infra.test_wake_runner import WakeModel, claim, observation, runner


async def test_wake_reports_a_reached_turn_bound(scenario):
    await scenario.item("claimed-row")
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_read", {"id": "claimed-row"})])])
    assert await runner(scenario, model, turns=1).run(
        claim(observation("claimed-row")),
    ) == WakeFailed("bound")
    assert model.turn == 1


async def test_wake_offers_only_graph_tools_and_its_one_objective(scenario):
    await scenario.item("claimed-row")
    model = WakeModel([])
    assert await runner(scenario, model).run(claim(observation("claimed-row"))) == WakeClosed()
    assert model.tools == {"graph_propose", "graph_commit", "graph_search", "graph_read"}
    store = DreamerInstructions(Path("nora/prompts/reflection"), metrics=Metrics())
    instruction = store.for_objective("wake")
    assert model.system == instruction.text
    assert set(instruction.versions) == {"role", "evidence", "wake", "ground-rules"}


async def test_wake_guidance_follows_the_offered_surface(scenario):
    await scenario.item("claimed-row")
    model = WakeModel([])
    assert await runner(scenario, model, offered={"graph_read", "graph_commit"}).run(
        claim(observation("claimed-row")),
    ) == WakeClosed()
    catalogue = model.prompt().split("<tool_catalogue", 1)[1].split("</tool_catalogue>", 1)[0]
    assert "graph_read" in catalogue and "graph_commit" in catalogue
    assert "graph_propose" not in catalogue and "graph_search" not in catalogue
    assert "your reply promises" not in catalogue


async def test_wake_act_pass_refuses_an_act(scenario):
    await scenario.item("claimed-row")

    def observe():
        authority = active_act_authority()
        assert authority is not None
        with pytest.raises(ActRefused, match="non_engagement_pass"):
            declare_act("platform.reply", ORIGIN, event="fixture", authority=authority)

    model = WakeModel([], observe)
    assert await runner(scenario, model).run(claim(observation("claimed-row"))) == WakeClosed()


@pytest.mark.beside_closed_rows(
    "pass_anchors._earlier_verdicts",
    "query_engine_session.anchor_keys",
    "retrieval_store._newest",
)
async def test_claimed_verdict_and_registered_correction_are_lesson_evidence(scenario):
    self_id = "fixture-wake-bot"
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons),
        RuntimeRevisions({}, scenario.policy, scenario.persons),
    )
    records = SqlRecordStore(
        scenario.engine, registration=registration,
        self_ids=lambda platform: frozenset({self_id}) if platform == "signal" else frozenset(),
    )
    for index, (sender, own, body) in enumerate((
        (PERSON, False, "Please use the original title next time."),
        (self_id, True, "Please use my own title next time."),
        (PERSON, False, "I prefer the third title."),
        (PERSON, False, "The generated title was ready."),
    )):
        sent_at = AT + timedelta(seconds=index)
        msg = NormalizedMessage(
            "signal", ROOM, "group", sender, None, int(sent_at.timestamp() * 1000), body, {},
            mentions=frozenset({self_id}) if index < 2 else frozenset(),
        )
        await records.append(message=msg, is_nora=own, person_id=None if own else PERSON)
    await scenario.item(
        "previous-room-unit", unit="other-unit", body="A different unit's transcript.",
        at=AT + timedelta(seconds=2),
    )
    deadline = AT + timedelta(minutes=1)
    await intention(scenario, "claimed-deadline", origin_room=ORIGIN, deadline=deadline)
    await intention(scenario, "unclaimed-deadline", origin_room=ORIGIN,
                    deadline=deadline + timedelta(seconds=1))
    room_slots = WakeRoomSlots(scenario.policy, slots(scenario))
    verifier = wire.intention_verifier(
        scenario.engine, lambda: deadline, max_poll_gap_seconds=900, room_slots=room_slots,
    )
    await verifier.run_once()
    stimuli = await SqlGraphStimuli(scenario.engine).read(UNIT)
    verdict, = (s for s in stimuli if s.kind == "verdict")
    await wire.intention_verifier(
        scenario.engine, lambda: deadline + timedelta(seconds=1), max_poll_gap_seconds=900,
        room_slots=room_slots,
    ).run_once()
    assert sum(s.kind == "verdict" for s in await SqlGraphStimuli(scenario.engine).read(UNIT)) == 2
    assert any(s.cues == ("self_reference",) for s in stimuli)
    assert {s.kind for s in stimuli} == {"strong_cue", "new_item", "verdict"}
    model = WakeModel([])
    latest = await scenario.now()
    assert await runner(scenario, model).run(
        WakeClaim(GROUP, stimuli, latest, "settled"),
    ) == WakeClosed()
    evidence = model.prompt().split("<outcomes_and_corrections", 1)[1]
    evidence = evidence.split("</outcomes_and_corrections>", 1)[0]
    assert "Messages addressed to you may correct" in evidence
    handle = re.search(r"\[([0-9a-f]+)\]", evidence)
    assert handle and verdict.graph_id.rsplit(":", 1)[-1].startswith(handle[1])
    assert verdict.graph_id not in evidence and 'kind="intention_outcome"' in evidence
    assert "Intention [claimed-deadline]" in evidence
    assert "Intention unknown" in evidence
    assert deadline.astimezone(HKT).isoformat(timespec="minutes") in evidence
    assert f"Owed to {PERSON}" in evidence
    assert "unclaimed-deadline" not in evidence
    assert "Please use the original title next time." in evidence
    assert "Please use my own title next time." not in evidence
    assert "I prefer the third title." not in evidence
    assert "The generated title was ready." not in evidence
    transcript = model.prompt().split("<transcript", 1)[1].split("</transcript>")[0]
    assert "The generated title was ready." in transcript
    assert "A different unit" not in transcript


async def test_wake_with_a_room_busy_write_fails_with_the_refusal(scenario):
    await intention(scenario, SUBJECT, origin_room=ORIGIN)
    room_slots = slots(scenario)
    room_slots.acquire(KEY)
    payload = {"operations": [opening(op="revise", base=SUBJECT)]}
    model = WakeModel([ScriptedTurn(tool_calls=[("graph_commit", payload)])])
    row = GraphStimulus(UNIT, "review_time", SUBJECT, AT, "clock", ORIGIN)
    assert await runner(scenario, model, admission=service(scenario, room_slots)).run(
        claim(row),
    ) == WakeFailed("room_busy")
    assert model.turn == 2
    assert "room_busy" in json.dumps(model.seen[-1])


@pytest.mark.parametrize("tool", ["graph_commit", "graph_propose"])
@pytest.mark.parametrize(("fault", "retry", "expected"), [
    ("none", None, "closed"),
    ("rollback", None, "released"),
    ("rollback", "same", "closed"),
    ("rollback", "other", "released"),
    ("rollback", "sibling", "released"),
    ("uncertain", None, "released"),
    ("uncertain", "same", "released"),
    ("lost_ack", None, "closed"),
])
async def test_wake_settles_only_confirmed_writes(scenario, tool, fault, retry, expected):
    class InterruptedGraph(SqlCognitiveGraph):
        attempts = 0

        async def write_admission(self, table, row, edges, **options):
            self.attempts += 1
            if self.attempts > 1 or fault == "lost_ack":
                await super().write_admission(table, row, edges, **options)
            if self.attempts == 1:
                raise GraphWriteError(commit_uncertain=fault != "rollback")

    await stimulus(scenario, "observed-source")
    claims = claim_store(scenario)
    batch = await claims.claim(GROUP, AT, POLICY)
    assert batch is not None
    engine = scenario.engine
    graph = InterruptedGraph(engine)
    identity = AdmissionIdentity(scenario.persons, scenario.policy)
    admission = AdmissionService(
        SqlAdmissionStore(SqlAdmissionRows(engine, identity), graph, engine),
        identity, LeakGuard(Doctrine((), "", "", "", "", 0), "fixture-canary"),
        content_checks=False, room_slots=WakeRoomSlots(scenario.policy, slots(scenario)),
    )
    op = opening(citations=["observed-source"]) if tool == "graph_commit" else claim_payload()
    calls = [] if fault == "none" else [(tool, {"operations": [op]})]
    if retry == "sibling":
        calls[0][1]["operations"].append({**op, "content": "A successful sibling."})
    elif retry:
        again = op if retry == "same" else {**op, "content": "Another generated write."}
        calls.append((tool, {"operations": [again]}))
    model = WakeModel([ScriptedTurn(tool_calls=calls)])
    outcome = await runner(scenario, model, admission=admission).run(batch)
    await claims.settle(batch, outcome, AT)
    [row] = await claim_rows(scenario)
    assert model.turn == len(calls) + 1
    if calls:
        assert "commit_uncertain" in json.dumps(model.seen[1])
    assert (row["state"], row["attempts"]) == (expected, int(expected == "released"))
    assert outcome == (WakeClosed() if expected == "closed" else WakeFailed("error"))
    attempts = sum(len(args["operations"]) for _, args in calls)
    assert graph.attempts == (1 if fault == "uncertain" else attempts)
