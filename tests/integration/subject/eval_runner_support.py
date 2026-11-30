"""Generated inputs for the front-door runner's integration tests: the case, the model, the run."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from aiohttp import web
from opentelemetry import trace

from evals.case import Anchor, Case, Counterfactual, Expectation, Message, Stimulus, World
from evals.runner import Runner
from nora.domain.models import PersonRef
from nora.domain.run_budget import RunBudget
from nora.subject.eval_evidence import RunEvidence
from nora.subject.obtain import SubjectSpec, default_policy
from nora.subject.sandbox import eval_host_lock
from nora.testing.causal_protocol import completion

ROOM = ("signal", "generated-room")
CUT_MS = 1_760_000_000_000
MILES = PersonRef("miles_novak", "Miles")
ADA = PersonRef("ada", "Ada")
JUDGE = "generated-judge"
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


def case(
    stimuli: tuple[Stimulus, ...], expect: tuple[Expectation, ...], *, name: str = "generated",
    world: World = WORLD, requires: tuple[str, ...] = (), seed: dict[str, Any] | None = None,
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
                 first_tool: tuple[str, dict[str, Any]] | None = None) -> None:
        self.verdict, self.reply, self.first_tool = verdict, reply, first_tool
        self.requests: list[dict[str, Any]] = []

    async def __call__(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self.requests.append(body)
        if body["model"] == JUDGE:
            return self._judge(body)
        tools = {tool["function"]["name"] for tool in body.get("tools", [])}
        answered = any(message["role"] == "tool" for message in body["messages"])
        if self.first_tool and self.first_tool[0] in tools and not answered:
            return await self._tool_call(request, body, *self.first_tool)
        if "send_reply" in tools and self.reply:
            return await self._tool_call(request, body, "send_reply", {"text": self.reply})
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
) -> Runner:
    spec = SubjectSpec(
        database_url="", workdir=tmp_path / "unused", policy=POLICY, identity=IDENTITY,
        overrides={"platforms.signal.mode": "bridge", "platforms.signal.enabled": True,
                   **(overrides or {})},
    )
    return Runner(
        source_url=source_url, subject=spec, model=model, judge_model=JUDGE,
        budget=budget or RunBudget(max_requests=12, max_output_tokens=400_000,
                                   stop_after_total_tokens=20_000),
        rubrics=rubrics(tmp_path, gates=gates), wait_seconds=wait_seconds, template=template,
    )


@contextmanager
def evidence_run(tmp_path: Path) -> Iterator[RunEvidence]:
    """A capturing evidence run on the shared process provider, as the CLI would hold."""
    from evals.backbone import _prefill_capture

    _prefill_capture()
    with eval_host_lock() as lock_fd:
        evidence = RunEvidence(run_id="generated-runner", metadata={
            "mode": "protocol-rehearsal", "behavior": "UNMEASURED"},
            lock_fd=lock_fd, private_root=tmp_path / "capture")
        with evidence.capture(trace.get_tracer_provider()):
            yield evidence


def trace_names(events: list[dict[str, Any]]) -> SimpleNamespace:
    """The finished spans of a window, by name."""
    return SimpleNamespace(names=[row["name"] for row in events if row["kind"] == "span_finished"])
