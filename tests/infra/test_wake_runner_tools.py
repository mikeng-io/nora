"""Exercise the wake tool surface, bounds and lesson evidence."""

import json
import re
from datetime import timedelta
from pathlib import Path

import pytest

from nora.app.wake_rooms import WakeRoomSlots
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.models import NormalizedMessage
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.instructions.dreamer import DreamerInstructions
from nora.memory import ActRefused, WakeClaim, WakeClosed, WakeFailed, declare_act, wire
from nora.memory.app.act_scope import active_act_authority
from nora.obs.metrics import Metrics
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.test_graph_debrief import opening
from tests.infra.test_retrieval_scope import (
    AT,
    PERSON,
    ROOM,
    UNIT,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_room_busy import KEY, SUBJECT, service, slots
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_claims import GROUP, ORIGIN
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
    instruction = DreamerInstructions(Path("nora/dreamer"), metrics=Metrics()).for_objective("wake")
    assert model.system == instruction.text
    assert set(instruction.versions) == {"wake", "dreamer"}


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
    evidence = model.prompt().split("<lesson_evidence", 1)[1].split("</lesson_evidence>")[0]
    assert "Intention verdicts and possible corrections" in evidence
    handle = re.search(r"aggregate: ([0-9a-f]+) \|", evidence)
    assert handle and verdict.graph_id.rsplit(":", 1)[-1].startswith(handle[1])
    assert verdict.graph_id not in evidence and 'kind="verdict"' in evidence
    assert "intention=claimed-deadline" in evidence
    assert '"ending": "unknown"' in evidence
    assert f'"ended_at": "{deadline.isoformat()}"' in evidence
    assert f"owed_to={scenario.persons.by_person[PERSON].name}" in evidence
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
