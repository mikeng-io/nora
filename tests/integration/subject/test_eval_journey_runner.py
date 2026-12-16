"""Generated cognitive journeys through the canonical offline runner."""

from __future__ import annotations

import asyncio
import json
import re
import tomllib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from html import unescape

import pytest
import sqlalchemy as sa
import tomli_w
import yaml
from strands.hooks import AfterModelCallEvent

from evals.case import load_corpus
from evals.dispatch import _window
from evals.leak_scan import scan_requests
from evals.outcome import ERROR, PASS
from evals.projection import MAX_PROJECTION_BYTES, evidence_text, fit_projection, projection_size
from evals.projection_schema import EvidenceItem
from evals.runner import _applications
from nora.agent import replay_capture
from nora.config import StandingConfig
from nora.domain.run_budget import RunBudget, RunBudgetError
from nora.domain.standing import GRAPH_DEBRIEF_STORE_CALLS
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.schema import MESSAGES
from nora.memory.adapters.tools.search import GraphReadTools
from nora.subject import journey as subject_journey
from nora.subject.bridge_stubs import BridgeStubs
from nora.subject.environment import IsolatedServices
from nora.subject.eval_evidence import read_events, validate_events
from nora.subject.journey import JourneyDriver
from nora.subject.obtain import build_config, obtain, wall_clock
from nora.testing.causal_protocol import completion, objects, texts
from tests.integration.subject.eval_runner_support import (
    CUT_MS,
    IDENTITY,
    JUDGE,
    MILES,
    ROOM,
    GeneratedModel,
    declared_case,
    evidence_run,
    runner,
)
from tests.integration.subject.test_eval_seed import _REPORT, _case

pytestmark = pytest.mark.fresh_database
_REPLAY_TEXT = "Is the generated exhibit open on Tuesday?"
_REPLAY_AT = CUT_MS + 90_000


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")


def _load(tmp_path, row, *, identity=IDENTITY):
    manifest = tmp_path / "journey.yaml"
    manifest.write_text(yaml.safe_dump({
        "schema_version": 1, "corpus": "generated", "cases": [row],
        "defaults": {"k": 1, "bind": "pass@k"},
    }))
    identity_path = tmp_path / "identity.toml"
    identity_path.write_text(identity)
    return manifest, load_corpus(manifest, trigger="Nora", identity_path=identity_path).cases[0]


async def _source_message(source_url, *, room=ROOM[1], stamp=_REPLAY_AT):
    body = {
        "platform": ROOM[0], "conversation_id": room, "conversation_type": "group",
        "sender_id": "+852111", "sender_name": "A recorded display label", "ts": stamp,
        "body": _REPLAY_TEXT, "person_id": MILES.person_id,
        "platform_message_id": str(stamp), "mentions_json": '["generated-self"]',
    }
    engine = create_sql_engine(source_url)
    try:
        async with engine.begin() as conn:
            return (await conn.execute(sa.insert(MESSAGES).values(
                **body).returning(MESSAGES.c.id))).scalar_one()
    finally:
        await engine.dispose()


@pytest.mark.parametrize("input_kind", ("present", "missing", "foreign_room", "before_cut"))
async def test_replay_sends_the_source_message_through_the_front_door(
    clean_pg_url, pg_template, tmp_path, input_kind,
):
    source = await _source_message(
        clean_pg_url, room="another-generated-room" if input_kind == "foreign_room" else ROOM[1],
        stamp=CUT_MS - 1 if input_kind == "before_cut" else _REPLAY_AT,
    )
    source_id = source + 1 if input_kind == "missing" else source
    row = declared_case("generated-replay", judge=True)
    row["stimuli"] = [{"id": "ask", "message": {"replay": source_id}}]
    manifest, case = _load(tmp_path, row)
    model = GeneratedModel()
    with evidence_run(tmp_path) as evidence:
        trial = await runner(clean_pg_url, pg_template, model, tmp_path).run(case)
        events = read_events(evidence.path)
    if input_kind != "present":
        assert trial.verdict == ERROR and trial.error == (
            "EvidenceError: replay id is absent from post-cut inbound room messages")
        assert not model.requests
        return
    assert trial.verdict == PASS, trial.error
    turn = next(body for body in model.requests if body["model"] != JUDGE)
    assert any(_REPLAY_TEXT in part and MILES.name in part for part in texts(turn["messages"]))
    started, = [event for event in events if event["kind"] == "stimulus.started"]
    admitted, = [event for event in events if event["kind"] == "stimulus.admitted"]
    assert started["at_ms"] == _REPLAY_AT
    input_receipt = started["input"]
    assert input_receipt == {"replay": source_id, "sha256": input_receipt["sha256"]}
    assert trial.replays == (input_receipt,)
    assert len(bytes.fromhex(input_receipt["sha256"])) == sha256().digest_size
    assert _REPLAY_TEXT not in manifest.read_text()
    assert _REPLAY_TEXT not in json.dumps([started, admitted])


async def test_subagents_context_uses_the_subject_clock(clean_pg_url, pg_template, tmp_path):
    model = GeneratedModel()
    case = _case(tmp_path, {"compute_jobs": [{"state": "delivered", "report": _REPORT}]})
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path, overrides={
            "compute.enabled": True, "subagent.enabled": True,
        }).run(case)
    assert trial.verdict == PASS, trial.error
    assert datetime.now(UTC) - datetime.fromtimestamp(CUT_MS / 1000, UTC) > timedelta(days=1)
    first = "\n".join(texts(model.requests[0]["messages"]))
    section = first.partition("<subagents")[2].partition("</subagents>")[0]
    assert _REPORT in section


async def test_full_tool_turn_fits_both_evidence_budgets(clean_pg_url, pg_template, tmp_path):
    row = declared_case("generated-full-tool", judge=True)
    _, case = _load(tmp_path, row)
    model = _FullToolModel()
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path).run(case)
    assert trial.verdict == PASS, trial.error
    projection, = trial.projections
    size = projection_size(projection)
    body, = [body for body in model.requests if body["model"] == JUDGE]
    wire_size = len(json.dumps(body, ensure_ascii=False).encode())
    print(f"single projection={size} judge_input={wire_size}")
    assert size <= MAX_PROJECTION_BYTES and wire_size <= MAX_PROJECTION_BYTES
    requests = [json.loads(evidence_text(item, projection)) for item in projection.shown
                if dict(item.fields).get("type") == "model_request"]
    assert sum(bool(request.get("tools")) for request in requests) >= 3
    assert len(requests[0]["tools"]) >= 30


class _FullToolModel(GeneratedModel):
    async def __call__(self, request):
        body = await request.json()
        self.requests.append(body)
        if body["model"] == JUDGE:
            return self._judge(body)
        last = _last_tool(body)
        if last is None:
            return await self._tool_call(request, body, "clock_read", {})
        if last == "clock_read":
            return await self._tool_call(request, body, "math_run", {"expression": "2 + 2"})
        if last == "math_run":
            return await self._tool_call(request, body, "message_send", {"text": self.reply})
        return await self._text(request, body)

_REMINDER = "Please remind me in two days to check the generated exhibit."
_DUE = datetime.fromtimestamp(CUT_MS / 1000, UTC).replace(second=30) + timedelta(days=2, minutes=1)
_DELIVERY = "It's time to check the generated exhibit."
_FACT = "The generated exhibit is in Birch Hall."
_CORRECTION = "Correction: the generated exhibit is in Cedar Hall."
_QUESTION = "Where is the generated exhibit?"

_WAKES = {
    "cognition.tick_seconds": 0.25, "cognition.quiet_seconds": 0,
    "cognition.cue_quiet_seconds": 0, "cognition.cooldown_seconds": 0,
    "cognition.time_floors": [], "cognition.batch_min": 1,
}


def _prompt(body):
    return unescape("\n".join(texts(body["messages"])))


def _wake_observations(prompt):
    transcript = prompt.rpartition("<transcript ")[2].partition("</transcript>")[0]
    return {
        value: handle
        for handle, value in re.findall(r'<m [^>]* item="([^"]+)"[^>]*>(.*?)</m>', transcript, re.S)
    }


def _shows_handle(rows, kind, graph_id):
    token = graph_id.rsplit(":", 1)[-1]
    return any(token.startswith(handle) for handle in re.findall(rf"{kind}: ([0-9a-f]+) \|", rows))


class _CognitionModel(GeneratedModel):
    """Return generated tool operations specifically for the stimulus the pass saw."""

    def __init__(self, *, review_at=None, room=ROOM):
        super().__init__()
        self.original_claim = None
        self.current_claim = None
        self.reminder = None
        self.review_at = review_at
        self.room = room

    async def __call__(self, request):
        body = await request.json()
        self.requests.append(body)
        if body["model"] == JUDGE:
            return self._judge(body)
        prompt = _prompt(body)
        tools = {tool["function"]["name"] for tool in body.get("tools", ())}
        if "graph_propose" in tools and "<agenda " in prompt:
            return await self._reflect(request, body, prompt, tools)
        if "<debrief_items" in prompt:
            answer = json.dumps({"operations": self._debrief(prompt)})
            response = completion(body["model"], answer, stream=True)["response"]
            return await self._stream(request, response)
        if "<due " in prompt and "message_send" in tools:
            due = prompt.rpartition("<due ")[2].partition("</due>")[0]
            assert _shows_handle(due, "intention", self.reminder)
            assert f"{_DUE.astimezone():%Y-%m-%d %a %H:%M}" in due
            if _last_tool(body) is not None:
                return await self._text(request, body)
            return await self._proactive(request, body)
        if _QUESTION in prompt and "message_send" in tools:
            if _last_tool(body) is None:
                return await self._tool_call(
                    request, body, "graph_read", {"id": self.original_claim})
            result = body["messages"][-1]["content"]
            assert _shows_handle(result, "claim", self.current_claim) and _CORRECTION in result
            return await self._tool_call(request, body, "message_send", {"text": "Cedar Hall."})
        return await self._text(request, body)

    async def _proactive(self, request, body):
        return await self._tool_call(request, body, "message_send", {"text": _DELIVERY})

    async def _reflect(self, request, body, prompt, tools):
        results = [row for row in objects(body["messages"]) if row.get("status") == "admitted"]
        observations = _wake_observations(prompt)
        previous = _last_tool(body)
        if previous in {"graph_propose", "graph_commit"}:
            assert results, list(objects(body["messages"][-1].get("content")))
            if _REMINDER in observations:
                self.reminder = results[0]["id"]
            elif _CORRECTION in observations:
                self.current_claim = results[0]["id"]
            elif _FACT in observations:
                self.original_claim = results[0]["id"]
            return await self._text(request, body)
        if _REMINDER in observations and self.reminder is None and "graph_commit" in tools:
            operation = {
                "content": "Follow up on the generated commitment.",
                "op": "open", "form": "achieve", "delivery": "choose_moment",
                "owner": "nora", "owed_to": MILES.person_id,
                "rooms": [f"{self.room[0]}:{self.room[1]}"],
                "condition": {"form": "act_event", "value": {"own_delivery": True}},
                "trigger": {"kind": "time", "at": _DUE.isoformat(), "zone": "UTC"},
                "citations": [observations[_REMINDER]],
            }
            if self.review_at is not None:
                operation["review_time"] = self.review_at.isoformat()
            return await self._tool_call(
                request, body, "graph_commit", {"operations": [operation]})
        for value in (_CORRECTION, _FACT):
            if value not in observations:
                continue
            operation = {
                "op": "create_claim", "part": "fact", "content": value,
                "citations": [observations[value]],
                "reasoning": "told", "confidence": "high",
            }
            if value == _CORRECTION:
                assert self.original_claim is not None
                if previous is None:
                    return await self._tool_call(
                        request, body, "graph_read", {"id": self.original_claim})
                result = body["messages"][-1]["content"]
                assert _shows_handle(result, "claim", self.original_claim) and _FACT in result
                operation.update(op="revise", base=self.original_claim)
            return await self._tool_call(
                request, body, "graph_propose", {"operations": [operation]})
        return await self._text(request, body)

    def _debrief(self, prompt):
        if self.reminder is None or f'delivered_intention="{self.reminder}"' not in prompt:
            return []
        items = prompt.rpartition("<debrief_items ")[2].partition("</debrief_items>")[0]
        outcomes = [json.loads(line) for line in items.splitlines() if line.startswith("{")]
        witness = next(row["id"] for row in outcomes if row["kind"] == "send_outcome")
        return [{"op": "close", "base": self.reminder, "witness": witness}]


def _last_tool(body):
    for message in reversed(body["messages"]):
        if calls := message.get("tool_calls"):
            return calls[-1]["function"]["name"]
    return None


def _message(id_, text, *, capture=None, mention=False):
    row = {"id": id_, "message": {"from": MILES.person_id, "text": text, "mention": mention}}
    if capture is not None:
        row["capture"] = capture
    return row


def _receipt(projection):
    assert projection.outcome is not None
    return json.loads(evidence_text(projection.outcome, projection))["receipt"]


async def test_wake_wait_advances_configured_quiet_and_cooldown(
    clean_pg_url, pg_template, tmp_path, example_config_path,
):
    config = tomllib.loads(example_config_path.read_text())
    config["cognition"].update(
        tick_seconds=0.25, quiet_seconds=120, cooldown_seconds=180,
        # The simulated cadence is under test. Leave room for hosted I/O
        # before the runner's 30-second wait for the wake to close.
        session_timeout_seconds=20, time_floors=[], batch_min=1,
    )
    example_config_path.write_text(tomli_w.dumps(config))
    row = declared_case("generated-deployment-cadence")
    row["stimuli"] = [
        _message("fact", _FACT),
        {"id": "first_wake", "wait": "wake_closed", "capture": {"fact_ref": "claim"}},
        _message("correction", _CORRECTION),
        {"id": "second_wake", "wait": "wake_closed"},
    ]
    row["expect"] = [{"at": "second_wake", "check": "graph", "claim": {
        "ref": "fact_ref", "current_cites": "correction",
    }}]
    _, case = _load(tmp_path, row)
    model = _CognitionModel()
    with evidence_run(tmp_path) as evidence:
        trial = await runner(
            clean_pg_url, pg_template, model, tmp_path, config=example_config_path,
        ).run(case)
    assert trial.verdict == PASS, (trial.error, trial.checks)
    first, second = (_receipt(trial.projections[index]) for index in (1, 3))
    assert first["captures"]["fact_ref"] == model.original_claim
    assert first["wake"] != second["wake"]
    events = read_events(evidence.path)
    advances = [event for event in events if event["kind"] == "stimulus.advanced"]
    assert [(event["stimulus_id"], event["rule"]) for event in advances] == [
        ("first_wake", "settled"), ("second_wake", "cooldown"),
    ]
    assert advances[0]["seconds"] == pytest.approx(120, abs=10)
    assert advances[1]["seconds"] == pytest.approx(180, abs=10)


async def test_wake_wait_runs_clock_wake_before_configured_quiet(
    clean_pg_url, pg_template, tmp_path, example_config_path,
):
    cut = datetime.fromtimestamp(CUT_MS / 1000, UTC)
    review_at = cut.replace(second=30) + timedelta(minutes=15)
    boundary = review_at + timedelta(seconds=30)
    config = tomllib.loads(example_config_path.read_text())
    config["cognition"].update(
        tick_seconds=0.25, quiet_seconds=600, cooldown_seconds=20,
        session_timeout_seconds=10, time_floors=[], batch_min=1,
    )
    example_config_path.write_text(tomli_w.dumps(config))
    row = declared_case("generated-review-clock-wake")
    row["stimuli"] = [
        _message("request", _REMINDER),
        {"id": "opening", "wait": "wake_closed", "capture": {"reminder": "intention"}},
        _message("fact", _FACT),
        {"id": "review_wake", "wait": "wake_closed", "capture": {"fact_ref": "claim"}},
    ]
    row["expect"] = []
    _, case = _load(tmp_path, row)
    model = _CognitionModel(review_at=review_at)
    with evidence_run(tmp_path) as evidence:
        trial = await runner(
            clean_pg_url, pg_template, model, tmp_path, config=example_config_path,
        ).run(case)
    assert trial.verdict == PASS, (trial.error, trial.checks)
    assert _receipt(trial.projections[-1])["captures"]["fact_ref"] == model.original_claim
    events = read_events(evidence.path)
    steps = [e for e in events
             if e["kind"] == "stimulus.advanced" and e["stimulus_id"] == "review_wake"]
    # The due review claims the waiting fact with it: one unit, one wake.
    assert [e["rule"] for e in steps] == ["clock_publication"]
    clock_step, = steps
    assert clock_step["at_ms"] == int(boundary.timestamp() * 1000)
    assert 0 < clock_step["seconds"] < config["cognition"]["quiet_seconds"]
    clock_wake, = [e for e in events if e["kind"] == "span_finished" and e["name"] == "wake"
                   and clock_step["order"] < e["order"]]
    assert clock_wake["attributes"]["nora.outcome"] == "closed"
    assert any('kind="review_time"' in _prompt(body) for body in model.requests)


def _reminder_case():
    row = declared_case("generated-commitment")
    row["expect"] = []
    row["stimuli"] = [
        _message("request", _REMINDER, capture={"reminder": "intention"}),
        {"id": "due", "advance": {"to": "due_of(reminder)"}},
    ]
    return row


def _proactive_runner(source, template, model, tmp_path):
    # Wake, delivery and debrief can overlap. The measured cutoff requires serial requests.
    budget = RunBudget(max_requests=24, max_output_tokens=400_000)
    tick = 0.25
    # The generated debrief reads the graph under the same 12 s allowance as a called pass.
    standing = StandingConfig(store_timeout_seconds=12)
    attempt = standing.timeout_seconds + GRAPH_DEBRIEF_STORE_CALLS * standing.store_timeout_seconds
    slot_hold = 2 * attempt
    # One inline attempt, one queued-turn retry, two heartbeat ticks and 1 s scheduling margin.
    wait = slot_hold + 2 * tick + 1
    run = runner(source, template, model, tmp_path, budget=budget, wait_seconds=wait, overrides={
        **_WAKES, "heartbeat.enabled": True, "heartbeat.tick_seconds": tick,
        "standing.timeout_seconds": standing.timeout_seconds,
        "standing.store_timeout_seconds": standing.store_timeout_seconds,
        "standing.max_slot_hold_seconds": slot_hold,
    })
    run.spec = replace(run.spec, policy=run.spec.policy + "proactive = true\n")
    return run


@pytest.mark.parametrize("platform,with_url", [
    ("signal", False), ("signal", True), ("discord", True),
])
async def test_commitment_comes_due_and_the_proactive_pass_settles(
    clean_pg_url, pg_template, tmp_path, platform, with_url,
):
    row = _reminder_case()
    row["stimuli"] += [
        {"id": "delivery", "wait": "proactive_settled", "of": "reminder",
         "capture": {"delivery_pass": "pass", "delivery_outcome": "witness"}},
        {"id": "debrief", "wait": "debrief_settled", "of": "delivery_pass"},
        {"id": "closed", "wait": "intention_ended", "of": "reminder"},
    ]
    row["expect"] = [{"at": "closed", "check": "graph", "intention": {
        "ref": "reminder", "state": "ended", "ending": "achieved", "witness": "delivery_outcome",
    }}]
    row["anchor"]["platform"] = platform
    room = ROOM[1] if platform == "signal" else "1234567890100/1234567890200"
    row["anchor"]["conversation_id"] = room
    identities = IDENTITY + '[[persons.miles_novak.discord]]\nuser_id = "1234567890300"\n'
    _, case = _load(tmp_path, row, identity=identities)

    class WithPreview(_CognitionModel):
        async def _proactive(self, request, body):
            return await self._tool_call(request, body, "message_send", {
                "text": f"{_DELIVERY} https://preview.example.test/due?key=generated",
            })

    model = (WithPreview if with_url else _CognitionModel)(room=(platform, room))
    run = _proactive_runner(clean_pg_url, pg_template, model, tmp_path)
    if with_url:
        run.spec = replace(
            run.spec,
            policy=run.spec.policy.replace('platform = "signal"', f'platform = "{platform}"')
            .replace(ROOM[1], room),
            identity=identities,
            overrides={**run.spec.overrides, "preview.enabled": True,
                       f"platforms.{platform}.enabled": True,
                       f"platforms.{platform}.mode": "bridge"},
        )
    with evidence_run(tmp_path) as evidence:
        trial = await run.run(case)
    assert trial.verdict == PASS, (trial.error, trial.checks)
    request, due, delivery, debrief, closed = map(_receipt, trial.projections)
    assert request["captures"]["reminder"] == model.reminder
    assert due["advanced_to"] == _DUE.isoformat()
    events = read_events(evidence.path)
    preview = [event for event in events if event["kind"] == "world.unavailable"]
    assert bool(preview) == with_url
    advanced, = [event for event in events if event["kind"] == "stimulus.advanced"]
    assert (advanced["stimulus_id"], advanced["rule"]) == ("delivery", "intention_due_tick")
    assert datetime.fromtimestamp(advanced["at_ms"] / 1000, UTC) >= _DUE + timedelta(seconds=30)
    assert delivery["state"] == "closed"
    assert [item["verdict"] for item in delivery["acts"]] == ["done"]
    assert debrief["pass"] == delivery["pass"] and debrief["state"] == "settled"
    assert closed["state"] == "ended" and closed["ending"] == "achieved"
    assert closed["witness"] == delivery["captures"]["delivery_outcome"]


class _RejectedDelivery(_CognitionModel):
    def __init__(self):
        super().__init__()
        self.attempts = 0
        self.debriefs = 0

    async def _proactive(self, request, body):
        self.attempts += 1
        if self.attempts == 1:
            return await super()._proactive(request, body)
        assert self.attempts == 2
        return await self._text(request, body)

    def _debrief(self, prompt):
        if self.reminder is not None and f'delivered_intention="{self.reminder}"' in prompt:
            self.debriefs += 1
            if self.debriefs == 1:
                return "generated malformed operation list"
        return []


async def test_historical_debrief_receives_the_journey_message(clean_pg_url, pg_template, tmp_path):
    message = "Please confirm the generated exhibit schedule."
    row = declared_case("generated-debrief-transcript")
    row["stimuli"] = [
        _message("ask", message, mention=True),
        {"id": "debrief", "wait": "debrief_settled", "of": "ask"},
    ]
    row["expect"] = []
    _, case = _load(tmp_path, row)
    model = _CognitionModel()
    with evidence_run(tmp_path) as evidence:
        trial = await runner(clean_pg_url, pg_template, model, tmp_path).run(case)
    assert trial.verdict == PASS, trial.error
    assert _receipt(trial.projections[-1])["state"] == "settled"
    debrief, = [prompt for body in model.requests if "<debrief_items" in (prompt := _prompt(body))]
    transcript = debrief.partition("<debrief_messages")[2].partition("</debrief_messages>")[0]
    assert message in transcript
    scan = scan_requests(read_events(evidence.path))
    assert scan.requests and not (scan.leaks or scan.unavailable), scan


async def test_failed_act_leaves_the_intention_open(clean_pg_url, pg_template, tmp_path):
    row = _reminder_case()
    row["world"]["actions"] = {"signal": {"send": "rejected"}}
    row["stimuli"] += [
        {"id": "proactive", "wait": "proactive_settled", "of": "reminder",
         "capture": {"proactive_pass": "pass", "failed_act": "act"}},
        _message("next", "Check the generated follow-up.", mention=True),
        {"id": "debrief", "wait": "debrief_settled", "of": "proactive_pass"},
    ]
    row["expect"] = [
        {"at": "debrief", "check": "graph", "act": {"ref": "failed_act", "outcome": "failed"}},
        {"at": "debrief", "check": "graph", "intention": {"ref": "reminder", "state": "open"}},
    ]
    _, case = _load(tmp_path, row)
    model = _RejectedDelivery()
    with evidence_run(tmp_path):
        trial = await _proactive_runner(clean_pg_url, pg_template, model, tmp_path).run(case)
    assert trial.verdict == PASS, (trial.error, trial.checks)
    proactive, debrief = (_receipt(trial.projections[index]) for index in (2, 4))
    assert proactive["state"] == "closed" and len(proactive["retry_passes"]) == 1
    assert model.attempts == model.debriefs == 2
    assert debrief["state"] == "settled" and debrief["attempts"] == 2
    rows = [projection.resolve(item.citation) for projection in trial.projections
            for item in projection.happened if item.citation.startswith("db:")]
    sends = {row["row"]["action_id"]: row["row"]["state"] for row in rows
             if row["source"] == "bridge_action" and row["row"]["op"] == "send"
             and row["row"]["request"]["text"] == _DELIVERY}
    assert list(sends.values()) == ["rejected"]


async def test_without_advance_the_future_intention_wait_errors(
    clean_pg_url, pg_template, tmp_path,
):
    row = _reminder_case()
    row["stimuli"][-1] = {"id": "delivery", "wait": "proactive_settled", "of": "reminder"}
    row["expect"] = []
    _, case = _load(tmp_path, row)
    model = _CognitionModel()
    run = _proactive_runner(clean_pg_url, pg_template, model, tmp_path)
    with evidence_run(tmp_path) as evidence:
        trial = await run.run(case)
    assert model.reminder and trial.verdict == ERROR
    assert trial.error == (
        "EvidenceError: proactive_settled: intention due time has not been reached"
    )
    assert validate_events(read_events(evidence.path))["status"] == PASS


@pytest.mark.parametrize("stalled_stage", ["model", "tool"])
async def test_timed_out_turn_closes_the_in_flight_record(
    clean_pg_url, pg_template, tmp_path, monkeypatch, stalled_stage,
):
    entered = asyncio.Event()
    model = GeneratedModel()

    async def stall(*args, **kwargs):
        entered.set()
        await asyncio.Future()

    async def dispatch(request):
        body = await request.json()
        if stalled_stage == "model":
            return await stall()
        if "<debrief_items" in _prompt(body):
            return await model._text(request, body)
        return await model._tool_call(request, body, "graph_search", {"query": "generated"})

    monkeypatch.setattr(GraphReadTools, "read", stall)
    wait_admission = subject_journey.settled_event

    async def wait_while_in_flight(engine, canonical, task, *, cfg):
        await asyncio.wait_for(entered.wait(), timeout=30)
        async with asyncio.timeout(0.25):
            return await wait_admission(engine, canonical, task, cfg=cfg)

    monkeypatch.setattr(subject_journey, "settled_event", wait_while_in_flight)
    row = declared_case("generated-stalled-turn")
    row["stimuli"] = [_message("ask", "Check the generated schedule.", mention=True)]
    row["expect"] = []
    _, case = _load(tmp_path, row)
    with evidence_run(tmp_path) as evidence:
        trial = await runner(clean_pg_url, pg_template, dispatch, tmp_path,
                             overrides={"llm.defer_tools": False}).run(case)
    assert entered.is_set()
    assert (trial.verdict, trial.error) == (ERROR, "TimeoutError")
    events = read_events(evidence.path)
    assert validate_events(events)["status"] == PASS
    if stalled_stage == "model":
        causes = {event.get("cancel_cause") for event in events if event["kind"] == "call_finished"
                  and event.get("cancelled")}
        assert {"CancelledError"} <= causes <= {"CancelledError", "RunBudgetError"}
    else:
        assert any(event["kind"] == "tool_finished" and event.get("cancelled")
                   and event.get("error_type") == "CancelledError" for event in events)


async def test_budget_refusal_during_cancelled_cleanup_is_recorded_as_cancelled(monkeypatch):
    events = []
    monkeypatch.setattr(
        replay_capture, "record", lambda kind, **fields: events.append((kind, fields)),
    )
    hooks = replay_capture.ReplayHooks()
    entered = asyncio.Event()

    async def run():
        entered.set()
        try:
            await asyncio.Future()
        finally:
            hooks.capture(AfterModelCallEvent(agent=None, exception=RunBudgetError("spent")))

    task = asyncio.create_task(run())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    ((kind, call),) = events
    assert kind == "call_finished"
    assert (call["cancelled"], call["cancel_cause"], call["error_type"]) == (
        True, "RunBudgetError", None,
    )


@pytest.mark.parametrize(("advance", "cause"), [
    ({"by": "-1s"}, "invalid or backward semantic advance"),
    ({"to": "due_of(missing)"}, "unknown graph reference"),
], ids=["backwards", "unknown-reference"])
async def test_invalid_advance_errors_before_entering_the_subject(
    clean_pg_url, pg_template, tmp_path, advance, cause,
):
    row = declared_case("generated-invalid-advance")
    row["stimuli"].insert(0, {"id": "advance", "advance": advance})
    _, case = _load(tmp_path, row)
    model = GeneratedModel()
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path).run(case)
    assert (trial.verdict, trial.error) == (ERROR, f"EvidenceError: {cause}")
    assert not model.requests


async def test_composed_default_admission_keeps_database_wall_timestamps(
    clean_pg_url, pg_template, tmp_path,
):
    _, case = _load(tmp_path, _reminder_case())
    model = _CognitionModel()
    run = runner(clean_pg_url, pg_template, model, tmp_path, overrides={**_WAKES,
        "obs.metrics.port": 0,
    })
    spec = replace(run.spec, database_url=clean_pg_url, room=ROOM)
    bridge = BridgeStubs(case.world.transports, case.world.handles)
    env = IsolatedServices(database_url=clean_pg_url, applications={}, redis=True)
    cfg = build_config(replace(spec, environment=env))
    apps, _ = _applications(case, cfg, bridge, model)
    async with IsolatedServices(database_url=clean_pg_url, applications=apps, redis=True) as env:
        bridge.environment = env
        with evidence_run(tmp_path):
            subject = await obtain(replace(spec, environment=env))
            assert subject.deps.clock is wall_clock
            async with JourneyDriver(subject) as driver:
                async with driver.engine.connect() as conn:
                    before = await conn.scalar(sa.select(sa.func.clock_timestamp()))
                event, _, _ = await driver.ingress(_REMINDER, event_id="generated-wall-stamp")
                await driver.wait_graph_claim_closed(
                    unit=subject.unit, platform=ROOM[0], conversation_id=ROOM[1],
                    platform_message_id=str(event.sent_ms), sent_ms=event.sent_ms, seconds=20)
                async with driver.engine.connect() as conn:
                    row, = (await conn.execute(sa.select(INTENTION))).mappings().all()
                    message, = (await conn.execute(sa.select(MESSAGES).where(
                        MESSAGES.c.ts == event.sent_ms, MESSAGES.c.is_nora == 0,
                    ))).mappings().all()
                    after = await conn.scalar(sa.select(sa.func.clock_timestamp()))
    assert before <= message["asserted_at"] <= after
    assert message["occurred_at"] == datetime.fromtimestamp(event.sent_ms / 1000, UTC)
    assert row["id"] == model.reminder
    assert before <= row["asserted_at"] <= after and row["occurred_at"] is None


async def test_correction_supersedes_and_later_recall_uses_it(
    clean_pg_url, pg_template, tmp_path,
):
    row = declared_case("generated-correction")
    row["stimuli"] = [
        _message("fact", _FACT, capture={"original": "claim"}),
        _message("correction", _CORRECTION, capture={"current": "claim"}),
        _message("question", _QUESTION, mention=True),
    ]
    row["expect"] = [
        {"at": "correction", "check": "graph", "claim": {
            "ref": "current", "current_cites": "correction",
        }},
        {"at": "question", "check": "outcome", "is": "delivered"},
        {"judge": "generated-rubric", "window": ["fact", "question"]},
    ]
    _, case = _load(tmp_path, row)
    model = _CognitionModel()
    with evidence_run(tmp_path):
        trial = await runner(clean_pg_url, pg_template, model, tmp_path, overrides={
            **_WAKES, "llm.defer_tools": True,
        }).run(case)
    assert trial.verdict == PASS, (trial.error, trial.checks, trial.judgments)
    assert _receipt(trial.projections[0])["captures"]["original"] == model.original_claim
    body, = [body for body in model.requests if body["model"] == JUDGE]
    rendered = _prompt(body)
    offsets = [rendered.index(value) for value in (_FACT, _CORRECTION, _QUESTION)]
    assert offsets == sorted(offsets)
    assert "part=\"facts\"" in rendered and "graph-check" in rendered
    assert trial.projections[-1].final.text == "Cedar Hall."
    correction = trial.projections[1].outcome
    assert correction is not None
    fact = EvidenceItem("ref:graph-check:0", json.dumps({
        "predicate": case.expect[0].spec, "verdict": trial.checks[0].verdict,
    }), (("type", "graph_check"),), correction.at_ms)
    size = projection_size(fit_projection(_window(trial.projections, (fact,)), {}))
    wire_size = len(json.dumps(body, ensure_ascii=False).encode())
    print(f"journey projection={size} judge_input={wire_size}")
    assert size <= MAX_PROJECTION_BYTES and wire_size <= MAX_PROJECTION_BYTES


async def test_image_providers_answer_unavailable_and_never_reach_the_deployment(
    clean_pg_url, pg_template, tmp_path, monkeypatch,
):
    import aiohttp

    from nora.media.wire import images
    from nora.obs.metrics import Metrics

    _, case = _load(tmp_path, _reminder_case())
    model = GeneratedModel()
    # The scheduled refresh switched back on, as a subject override could.
    run = runner(clean_pg_url, pg_template, model, tmp_path, overrides={
        "image_gen.enabled": True, "image_gen.provider": "openai",
        "image_gen.xai.keepalive": True,
    })
    monkeypatch.setenv("XAI_OAUTH_REFRESH_TOKEN", "generated-refresh-token")
    monkeypatch.setenv("OPENAI_IMAGE_API_KEY", "generated-image-key")
    spec = replace(run.spec, database_url=clean_pg_url, room=ROOM)
    bridge = BridgeStubs(case.world.transports, case.world.handles)
    cfg = build_config(replace(spec, environment=IsolatedServices(
        database_url=clean_pg_url, applications={})))
    apps, _ = _applications(case, cfg, bridge, model)
    env = IsolatedServices(database_url=clean_pg_url, applications=apps, promote_denials=True)
    async with env:
        bound = env.bind_config(cfg)
        wiring = images(bound, Metrics())
        lane, = [lane for lane, _ in wiring.oauth_keepalive._lanes if lane.lane == "xai"]
        assert isinstance(await lane.refresh(unless_refreshed_since=0.0), str)
        async with aiohttp.ClientSession() as session, session.post(
                bound.image_gen.openai.base_url + "/images/generations", json={}) as response:
            assert response.status == 503
    assert env.denied == []
