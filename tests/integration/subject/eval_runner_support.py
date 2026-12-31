"""Generated inputs for the front-door runner's integration tests: the case, the model, the run."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from aiohttp import web
from opentelemetry import trace

from evals.case import Anchor, Case, Counterfactual, Expectation, Message, Seed, Stimulus, World
from evals.runner import Runner
from nora.domain.models import PersonRef
from nora.domain.run_budget import RunBudget
from nora.infra.sql.cognitive_graph_schema import EDGE
from nora.subject.eval_evidence import RunEvidence
from nora.subject.obtain import SubjectSpec, default_policy
from nora.subject.sandbox import eval_live_slot
from nora.subject.sandbox_registration import RegisteredTemplates
from nora.testing.chat_completions import completion

ROOM = ("signal", "generated-room")
CUT_MS = 1_760_000_000_000
MILES = PersonRef("miles_novak", "Miles")
ADA = PersonRef("ada", "Ada")
JUDGE = "generated-judge"
ROUTED_JUDGE = "generated-routed-judge"
MODEL_UPSTREAM = "http://localhost:20128/v1"
IDENTITY = (
    '[persons.miles_novak]\nname = "Miles"\n'
    '[[persons.miles_novak.signal]]\nphone = "+852111"\n'
    '[persons.ada]\nname = "Ada"\n'
    '[[persons.ada.signal]]\nphone = "+852222"\n'
)
#: Only Miles may trigger her; Ada's messages settle as `silent:sender_not_allowed`.
POLICY = (default_policy(ROOM, unit="generated-unit")
          .replace('persons = "*"', 'persons = ["miles_novak"]') + "home_room = true\n")
WORLD = World({}, {}, {"signal": "up"}, {"signal": "generated-self"})
REPLY = "Generated reply for the case."


async def exchange_id(conn, message_graph_id):
    return await conn.scalar(sa.select(EDGE.c.src_id).where(
        EDGE.c.writer == "SqlExchanges", EDGE.c.type == "cites",
        EDGE.c.dst_id == message_graph_id, EDGE.c.state == "live",
    ))


def case(
    stimuli: tuple[Stimulus, ...], expect: tuple[Expectation, ...], *, name: str = "generated",
    world: World = WORLD, requires: tuple[str, ...] = (), seed: Seed | None = None,
    facts: dict[str, Any] | None = None,
) -> Case:
    return Case(
        id=name, version=1, anchor=Anchor(ROOM[0], ROOM[1], CUT_MS), requires=requires,
        counterfactual=Counterfactual("input", "generated variation") if seed else None,
        world=world, seed=seed, facts=facts or {}, stimuli=stimuli, expect=expect, tags=(),
    )


def say(identifier: str, sender: PersonRef = MILES, *, mention: bool = True,
        text: str = "generated question") -> Stimulus:
    return Stimulus(identifier, message=Message(sender, text, mention))


def check(at: str, kind: str, **spec: Any) -> Expectation:
    return Expectation(at, kind, None, None, spec)


def judged(at: str, rubric: str = "generated-rubric", note: str | None = None) -> Expectation:
    return Expectation(at, None, rubric, note, {})


class GeneratedModel:
    """The subject's and the judge's model endpoint: each answer from its own request."""

    def __init__(self, *, verdict: str = "met", reply: str = REPLY,
                 first_tool: tuple[str, dict[str, Any]] | None = None,
                 judge_model: str = JUDGE) -> None:
        self.verdict, self.reply, self.first_tool = verdict, reply, first_tool
        self.judge_model = judge_model
        self.requests: list[dict[str, Any]] = []

    async def __call__(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self.requests.append(body)
        if body["model"] == self.judge_model:
            return self._judge(body)
        tools = {tool["function"]["name"] for tool in body.get("tools", [])}
        answered = any(message["role"] == "tool" for message in body["messages"])
        if self.first_tool and self.first_tool[0] in tools and not answered:
            return await self._tool_call(request, body, *self.first_tool)
        if "message_send" in tools and self.reply:
            return await self._tool_call(request, body, "message_send", {"text": self.reply})
        return await self._text(request, body)

    def _judge(self, body: dict[str, Any]) -> web.Response:
        text = body["messages"][-1]["content"]
        tag = re.search(r"<item\b([^<>]*)>", text)
        found = re.search(r'\bid="([^"]+)"', tag.group(1)) if tag else None
        cited = [found.group(1)] if found else []
        answer = {"reasoning": "generated judgement", "verdict": self.verdict, "citations": cited}
        response = completion(JUDGE, json.dumps(answer))["response"]
        return web.json_response(response["json"], headers=response["headers"])

    async def _tool_call(self, request: web.Request, body: dict[str, Any], name: str,
                         arguments: dict[str, Any]) -> web.StreamResponse:
        response = completion(body["model"], "", stream=True)["response"]
        response["chunks"][0]["choices"][0]["delta"] = {
            "role": "assistant", "tool_calls": [{
                "index": 0, "id": "generated-reply", "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)}}]}
        response["chunks"][1]["choices"][0]["finish_reason"] = "tool_calls"
        return await self._stream(request, response)

    async def _text(self, request: web.Request, body: dict[str, Any]) -> web.StreamResponse:
        response = completion(body["model"], "Generated terminal response.",
                              stream=bool(body.get("stream")))["response"]
        if "json" in response:
            return web.json_response(response["json"], headers=response["headers"])
        return await self._stream(request, response)

    @staticmethod
    async def _stream(request: web.Request, response: dict[str, Any]) -> web.StreamResponse:
        stream = web.StreamResponse(headers=response["headers"])
        await stream.prepare(request)
        for chunk in response["chunks"]:
            await stream.write(f"data: {json.dumps(chunk)}\n\n".encode())
        await stream.write(b"data: [DONE]\n\n")
        return stream


def rubrics(tmp_path: Path, *, gates: str = "[controls]", name: str = "generated-rubric") -> Path:
    path = tmp_path / "rubrics.yaml"
    path.write_text(
        f"{name}:\n  text: Generated criterion.\n  gates: {gates}\n", encoding="utf-8")
    return path


def runner(
    source_url: str, template: str, model: GeneratedModel, tmp_path: Path, *,
    budget: RunBudget | None = None, wait_seconds: float = 30,
    overrides: dict[str, Any] | None = None, gates: str = "[controls]",
    config: Path | None = None, template_cut: datetime | None = None,
    registered_templates: RegisteredTemplates | None = None,
) -> Runner:
    spec = SubjectSpec(
        database_url="", workdir=tmp_path / "unused", policy=POLICY, identity=IDENTITY,
        config=config,
        overrides={"platforms.signal.mode": "bridge", "platforms.signal.enabled": True,
                   **(overrides or {})},
    )
    return Runner(
        revocation_authority_url=source_url,
        source_url=source_url,
        template_cut=template_cut or datetime.fromtimestamp(CUT_MS / 1000, UTC),
        subject=spec,
        model=model,
        judge_model=JUDGE,
        budget=budget
        or RunBudget(
            max_requests=12,
            max_output_tokens=400_000,
            stop_after_total_tokens=20_000,
        ),
        rubrics=rubrics(tmp_path, gates=gates),
        wait_seconds=wait_seconds,
        template=template,
        registered_templates=registered_templates,
    )


@contextmanager
def evidence_run(tmp_path: Path) -> Iterator[RunEvidence]:
    """A capturing evidence run on the shared process provider, as the CLI would hold."""
    from evals.backbone import _prefill_capture

    _prefill_capture()
    with eval_live_slot() as lock_fd:
        evidence = RunEvidence(run_id="generated-runner", metadata={
            "mode": "protocol-rehearsal", "behavior": "UNMEASURED"},
            lock_fd=lock_fd, private_root=tmp_path / "capture")
        with evidence.capture(trace.get_tracer_provider()):
            yield evidence


def trace_names(events: list[dict[str, Any]]) -> SimpleNamespace:
    """The finished spans of a window, by name."""
    return SimpleNamespace(names=[row["name"] for row in events if row["kind"] == "span_finished"])


def _run_inputs(tmp_path: Path, *cases: dict, config: Path, k: int, family_status: str):
    """Generated plan inputs, a private calibration receipt and its test-only lock approval."""
    import hashlib
    import subprocess
    from dataclasses import replace

    import yaml

    from evals.approvals import append_approval
    from evals.calibrate import write_receipt
    from evals.judge_lock import JudgeLock, judge_version, lock_hash, write_lock
    from evals.receipt_integrity import receipt_content_id

    root = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", str(root)], check=True)  # noqa: S603
    subprocess.run(  # noqa: S603
        ["git", "-C", str(root), "-c", "user.name=Generated",
         "-c", "user.email=generated@example.test", "-c", "commit.gpgsign=false",
         "commit", "-qm", "generated test revision", "--allow-empty"], check=True)
    corpora = tmp_path / "corpora"
    corpora.mkdir()
    manifest = {"schema_version": 1, "corpus": "generated", "defaults": {"k": k, "bind": "pass@k"},
                "cases": list(cases)}
    (corpora / "generated.yaml").write_text(yaml.safe_dump(manifest))
    identity, policy, calibration = (tmp_path / name for name in ("identity", "policy", "set"))
    identity.write_text(IDENTITY)
    policy.write_text(POLICY)
    calibration.write_text("generated calibration")
    evidence = tmp_path / "evidence"
    evidence.mkdir(mode=0o700)
    approvals_dir = tmp_path / "approvals"
    approvals_dir.mkdir(mode=0o700)
    approvals = approvals_dir / "approvals.jsonl"
    version = judge_version()
    calibration_digest = hashlib.sha256(calibration.read_bytes()).hexdigest()
    payload = {
        "judge_version": version, "calibration_set_digest": calibration_digest,
        "served_model": JUDGE + "-served", "families": {"controls": {"status": family_status}},
    }
    receipt_id = receipt_content_id(payload)
    payload["receipt_id"] = receipt_id
    calibration_receipt = write_receipt(payload, tmp_path / "calibration-evidence")
    lock = JudgeLock(1, version, JUDGE, JUDGE + "-served", "generated-subject",
                     calibration_digest, 256 * 1024, receipt_id, None)
    lock = replace(lock, operator_approval=f"lock:{lock_hash(lock)}")
    lock_path = tmp_path / "judge.lock"
    write_lock(lock, lock_path)
    append_approval("lock", lock_hash(lock), path=approvals)
    return SimpleNamespace(
        root=root, corpora=corpora, lock_path=lock_path, calibration=calibration,
        approvals=approvals, calibration_receipt=calibration_receipt, evidence=evidence,
        plan=tmp_path / "plan.json", identity=identity, policy=policy,
        config=config, rubrics=rubrics(tmp_path))


@pytest.fixture
def inputs_for(tmp_path, example_config_path, monkeypatch):
    monkeypatch.setenv("NORA_EVAL_EVIDENCE", str(tmp_path / "calibration-evidence"))

    def build(*cases, k=1, family_status="pass"):
        return _run_inputs(tmp_path, *cases, config=example_config_path, k=k,
                           family_status=family_status)
    return build


def declared_case(
    name: str, *, outcome: str = "delivered", smoke: bool = False,
    judge: bool = False, sender: str = "miles_novak", mention: bool = True,
) -> dict[str, Any]:
    row: dict[str, Any] = {"id": name, "version": 1, "tags": ["smoke"] if smoke else [],
           "anchor": {"platform": ROOM[0], "conversation_id": ROOM[1], "before_ms": CUT_MS},
           "world": {"transports": dict(WORLD.transports), "handles": dict(WORLD.handles)},
           "stimuli": [{"id": "ask", "message": {
               "from": sender, "mention": mention, "text": name}}],
           "expect": [{"at": "ask", "check": "outcome", "is": outcome}]}
    if judge:
        row["expect"].append({"at": "ask", "judge": "generated-rubric"})
    return row


def configure_live_models(path: Path, upstream: str = MODEL_UPSTREAM) -> None:
    """Use the template's model settings with all describers on the one gateway."""
    text = path.read_text(encoding="utf-8")
    template = 'base_url = "https://api.openai.com/v1"'
    assert template in text
    text = text.replace(template, f'base_url = "{upstream}"')
    path.write_text(text + f'\n[model_routes.eval_judge]\nmodel = "{ROUTED_JUDGE}"\n',
                    encoding="utf-8")
