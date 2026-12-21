"""Persist the real eval/SDK trajectory using only a local synthetic model transport."""
from __future__ import annotations

import json
import logging
import os
import stat

import httpx
import pytest
from opentelemetry import trace
from strands import tool
from strands_evals import Case, Experiment

import evals.__main__ as cli
import evals.backbone as backbone
from nora.agent import factory
from nora.agent.surface import ToolScope, ToolShelf, ToolSurface, deferred_surface
from nora.subject.eval_evidence import EvidenceError
from nora.subject.sandbox import eval_host_lock
from tests.integration.eval_observability_env import (
    capture,
    model_round_trip,
    rows,
)
from tests.integration.eval_observability_env import (
    evidence_root as evidence_root,
)
from tests.integration.test_grading_contract import generated_cli_contract as generated_cli_contract
from tests.integration.test_spike_visibility import configured_sink
from tests.integration.test_spike_visibility import otlp_wire as otlp_wire


def test_real_case_request_tools_results_logs_and_report_are_durable(evidence_root, monkeypatch):
    requests = []

    async def drive(case, spec):
        shelf = ToolShelf()
        shelf.stock({"later_tool": object()})
        ToolSurface(scope=ToolScope(platform="signal"), tools=[], resident=("next_number",),
                    shelf=shelf, admitted=("next_number", "later_tool"), render=lambda *a: [])
        logging.getLogger("generated.eval").warning("generated warning")
        await model_round_trip(requests)
        return {"output": "6", "environment_state": [
            backbone.EnvironmentState(name=backbone.NORA_SAID, state=1),
        ]}

    monkeypatch.setattr(backbone, "_drive_uncaptured", drive)
    experiment = Experiment(cases=[Case(name="generated-case", input="5")],
                            evaluators=[backbone.MeetsGrader()])
    monkeypatch.setattr(cli, "experiment_for", lambda *a, **k: (
        experiment, backbone.nora_task(backbone.Spec(source_url="", entry="tag"))))
    monkeypatch.setattr(cli, "census", lambda _, *, cohort, plugins: "generated census")
    with eval_host_lock() as fd:
        evidence = capture(fd)
        with evidence.capture(trace.get_tracer_provider()):
            cli._run_one("generated", source_url="", judge=None, sample=1)
            evidence.exit_code = 0
    data = rows(evidence)
    assert len(requests) == 2  # actual SDK formatting and tool execution ran
    from scripts.cognition_loop.trajectory import terminal_response

    terminal = terminal_response(data)
    assert terminal["status"] == "observed", terminal
    assert terminal["text"].strip() == "6"
    assert terminal["attempt_id"] and terminal["invocation_id"]
    dispatched = [r for r in data if r["kind"] == "event" and r["name"] == "nora.model.request"]
    assert [json.loads(r["attributes"]["nora.model.request.body"]) for r in dispatched] == requests
    saved = [(r, e) for r in data if r["kind"] == "span_finished" for e in r["events"]
             if e["name"] == "nora.model.request"]
    assert len(saved) == len(dispatched)
    assert [json.loads(e["attributes"]["nora.model.request.body"]) for _, e in saved] == requests
    assert all(r["name"] == "chat" for r, _ in saved)
    assert any(r["kind"] == "case_result" and
               r["result"]["environment_state"][0]["state"] == 1 for r in data)
    assert any(r["kind"] == "corpus_report" and r["report"]["cases"] for r in data)
    assert any(r["kind"] == "log" and r["message"] == "generated warning"
               and r["severity_number"] == 13 for r in data)
    surfaces = [json.loads(r["attributes"]["nora.tools.surface"])
                for r in data if r["kind"] == "event" and r["name"] == "nora.tools.surface"]
    assert surfaces == [{"admitted": ["later_tool", "next_number"],
                         "resident": ["next_number"], "deferred": ["later_tool"],
                         "platform": "signal", "grant": None,
                         "deferred_schemas": {"later_tool": {
                             "status": "unavailable",
                             "note": "Deferred tool schema unavailable."}}}]
    case = next(r for r in data if r["kind"] == "case_started")
    assert all(r["case_id"] == case["case_id"] for r in data
               if r["kind"] in ("case_result", "case_finished"))
    assert next(r for r in data if r["kind"] == "run_finished")["exit_code"] == 0
    assert stat.S_IMODE(evidence.path.stat().st_mode) == 0o700
    assert stat.S_IMODE((evidence.path / "events.jsonl").stat().st_mode) == 0o600
    assert "generated-private-auth-value" not in (evidence.path / "events.jsonl").read_text()


@pytest.mark.asyncio
async def test_eval_span_events_are_private_positive_controls_and_public_absent(evidence_root):
    from io import StringIO

    from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor

    from nora.subject.eval_evidence import read_events
    from tests.integration.test_span_parity import (
        _completion,
        _invoke_with_responder,
        _predispatch_cancel,
        _tool_round,
    )

    external = StringIO()
    backbone._prefill_capture()
    trace.get_tracer_provider().add_span_processor(
        SimpleSpanProcessor(ConsoleSpanExporter(out=external))
    )
    requests = []
    with eval_host_lock() as fd:
        evidence = capture(fd)
        with evidence.capture(trace.get_tracer_provider()):
            await model_round_trip(requests, rounds=2, reasoning_prefill=True)
            await _tool_round("hook_veto")
            await _tool_round("arg_validation_refusal")
            await _predispatch_cancel()
            surface = deferred_surface([])

            async def complete_surface(request, index):
                return _completion("generated surface answer")

            await _invoke_with_responder(
                complete_surface, tools=surface.tools, leading_hooks=surface.hooks
            )
    events = read_events(evidence.path)
    private_span_events = {
        event["name"] for row in events if row["kind"] == "span_finished"
        for event in row["events"]
    }
    eval_only_events = {
        "nora.model.request", "call_started", "call_cancelled", "call_finished",
        "tool_started", "tool_finished", "transport_started", "transport_response",
        "transport_finished", "model_response_choice", "reasoning_carry", "nora.tools.surface",
    }
    assert eval_only_events <= private_span_events
    assert not any(name in external.getvalue() for name in eval_only_events)


def test_diagnostic_artifacts_stay_private_and_cannot_replace_files(evidence_root, tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"unchanged")
    with eval_host_lock() as fd:
        evidence = capture(fd)
        with evidence.capture(trace.get_tracer_provider()):
            evidence.retain("generated.json", b"generated input")
            assert (evidence.path / "generated.json").read_bytes() == b"generated input"
            assert stat.S_IMODE((evidence.path / "generated.json").stat().st_mode) == 0o600
            with pytest.raises(FileExistsError):
                evidence.retain("generated.json", b"replacement")
            (evidence.path / "link.json").symlink_to(outside)
            with pytest.raises(FileExistsError):
                evidence.retain("link.json", b"replacement")
            for name in ("../outside.json", str(outside), "", ".", ".."):
                with pytest.raises(ValueError, match="filename"):
                    evidence.retain(name, b"replacement")
            assert outside.read_bytes() == b"unchanged"
            assert (evidence.path / "generated.json").read_bytes() == b"generated input"


def test_started_case_and_failure_survive_interrupt_and_lock_releases(evidence_root):
    with pytest.raises(SystemExit), eval_host_lock() as fd:
        evidence = capture(fd)
        with evidence.capture(trace.get_tracer_provider()), evidence.case(
                "interrupted", input="generated", metadata={}):
            evidence.record("call_started", invocation_id="generated", attempt_id="generated:0:1")
            raise SystemExit(143)
    data = rows(evidence)
    assert any(r["kind"] == "case_started" for r in data)
    assert next(r for r in data if r["kind"] == "run_failed")["exit_code"] == 143
    assert not any(r["kind"] == "run_finished" for r in data)
    from nora.subject.eval_evidence import read_events, validate_events
    assert validate_events(data)["status"] == "ERROR"
    with eval_host_lock() as fd:
        assert os.fstat(fd).st_ino > 0
    assert read_events(evidence.path) == data
    record = evidence.path / "events.jsonl"
    lines = record.read_bytes().splitlines(keepends=True)
    record.write_bytes(b"".join(lines[:1] + lines[2:]))
    with pytest.raises(EvidenceError, match="dropped_event"):
        read_events(evidence.path)


def test_unwritable_evidence_stops_before_work_and_never_finishes_ok(evidence_root, monkeypatch):
    work = []
    with eval_host_lock() as fd:
        evidence = capture(fd)
        def disk_full(*_):
            raise OSError("generated disk full")
        monkeypatch.setattr(os, "write", disk_full)
        with pytest.raises(EvidenceError), evidence.capture(trace.get_tracer_provider()):
            work.append("unrecorded work")
    assert work == [] and evidence.failure
    assert not rows(evidence)


def test_a_private_artifact_is_required_before_any_case(evidence_root):
    evidence_root.mkdir(mode=0o755)
    with eval_host_lock() as fd, pytest.raises(EvidenceError, match="0700"):
        capture(fd)
    assert not list(evidence_root.iterdir())


def test_mid_run_disk_failure_invalidates_later_work_and_releases_lock(evidence_root, monkeypatch):
    reached = []
    with eval_host_lock() as fd:
        evidence = capture(fd)
        with pytest.raises(EvidenceError), evidence.capture(trace.get_tracer_provider()):
            with evidence.case("first", input="generated", metadata={}):
                evidence.result({"output": "saved"})
            original_write = os.write
            def disk_full(*args):
                if args[0] == evidence._fd:
                    raise OSError("generated full disk")
                return original_write(*args)
            monkeypatch.setattr(os, "write", disk_full)
            with evidence.case("second", input="generated", metadata={}):
                reached.append("unrecorded second case")
    assert reached == []
    data = rows(evidence)
    assert any(r["kind"] == "case_result" for r in data)
    assert not any(r["kind"] == "run_finished" for r in data)
    with eval_host_lock():
        pass


def test_cli_capture_failure_refuses_before_execution(
        evidence_root, monkeypatch, example_config_path, tmp_path, otlp_wire,
        generated_cli_contract):
    config = tmp_path / "generated.toml"
    configured_sink(example_config_path, config)
    reached, writes = [], []
    def disk_full(*args):
        writes.append(args[0])
        raise OSError("generated full disk")
    monkeypatch.setattr(os, "write", disk_full)
    monkeypatch.setattr(cli, "_execute", lambda *a, **k: reached.append(True) or 0)
    monkeypatch.setattr("sys.argv", ["python -m evals", "tool_selection",
                                    "--deployment-config", str(config)])
    assert cli.main() == 2
    assert reached == [] and writes


@pytest.mark.parametrize("failure", ["root_is_file", "unreadable_config"])
def test_cli_preparation_oserror_is_a_clean_refusal(
        evidence_root, monkeypatch, capsys, failure, example_config_path, tmp_path, otlp_wire,
        generated_cli_contract):
    config = tmp_path / "generated.toml"
    configured_sink(example_config_path, config)
    injected = []
    monkeypatch.setattr("sys.argv", ["python -m evals", "tool_selection",
                                    "--deployment-config", str(config)])
    reached = []
    if failure == "root_is_file":
        evidence_root.write_text("generated regular file")
    else:
        def denied(*_):
            injected.append(True)
            raise PermissionError("generated unreadable config")
        monkeypatch.setattr(cli, "fingerprint", denied)
    monkeypatch.setattr(cli, "_execute", lambda *a, **k: reached.append(True) or 0)
    assert cli.main() == 2
    assert reached == []
    assert "refusing to run: cannot prepare private eval evidence" in capsys.readouterr().err
    if failure == "unreadable_config":
        assert injected


def test_no_private_capture_event_outside_eval(evidence_root):
    from nora.agent.telemetry import record_eval_model_wire

    backbone._prefill_capture()
    exporter = backbone._prefill_capture()
    exporter.clear()
    with trace.get_tracer(__name__).start_as_current_span("ordinary-test"):
        record_eval_model_wire(b'{"model":"generated","tools":[]}',
                               transport_attempt_id="generated")
    spans = exporter.get_finished_spans()
    assert spans
    assert not any(e.name == "nora.model.request" for span in spans for e in span.events)


def test_default_evidence_is_mandatory_without_remote_export(evidence_root, monkeypatch, tmp_path):
    monkeypatch.delenv("NORA_EVAL_EXCHANGES")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "private-state"))
    with eval_host_lock() as fd:
        evidence = capture(fd)
        with evidence.capture(trace.get_tracer_provider()):
            evidence.exit_code = 0
    assert evidence.path.parent == tmp_path / "private-state/nora/evals"
    assert rows(evidence)[0]["kind"] == "run_started"
    assert any(r["kind"] == "run_finished" for r in rows(evidence))


@pytest.mark.asyncio
async def test_request_write_failure_prevents_model_dispatch(evidence_root, monkeypatch):
    requests = []
    with eval_host_lock() as fd:
        evidence = capture(fd)
        with pytest.raises(EvidenceError), evidence.capture(trace.get_tracer_provider()):
            original_write = os.write
            def fail_request(fd, data):
                if fd == evidence._fd and b'nora.model.request' in bytes(data):
                    raise OSError("generated write refusal")
                return original_write(fd, data)
            monkeypatch.setattr(os, "write", fail_request)
            await model_round_trip(requests)
    assert requests == []
    assert any(r["kind"] == "run_started" for r in rows(evidence))
    assert not any(r["kind"] == "run_finished" for r in rows(evidence))




def test_production_composition_has_no_capture_hooks_or_private_events():
    from nora.agent.replay_capture import hooks, record
    from nora.obs.tracing import eval_capture_enabled
    assert not eval_capture_enabled()
    assert hooks() == []
    record("generated_noop", content="GENERATED_PRODUCTION_SENTINEL")


def test_tag_and_cognition_factories_leave_capture_disabled(monkeypatch):
    from nora.agent.replay_capture import ReplayHooks
    seen = []
    monkeypatch.setattr(factory, "Agent", lambda **kwargs: seen.append(kwargs) or kwargs)
    guard = object()
    retry = factory.build_retry_policy(timeout_seconds=5)
    common = {"model": object(), "system_prompt": "generated", "tools": [], "guard": guard,
              "trace_attributes": {}, "retry": retry}
    factory.create_agent(**common, pre_fill=[])
    factory.create_dream_agent(**common)  # Cognition's production constructor
    assert len(seen) == 2
    assert all(row["hooks"][0] is guard for row in seen)
    assert not any(isinstance(h, ReplayHooks) for row in seen for h in row["hooks"])
    from nora.agent.span_parity import SpanParityHooks
    assert all(any(isinstance(h, SpanParityHooks) for h in row["hooks"]) for row in seen)


async def test_structured_call_captures_beta_parse(evidence_root):
    from pydantic import BaseModel

    from nora.agent.structured import ask_structured
    from nora.subject.eval_evidence import read_events, validate_events

    class GeneratedResult(BaseModel):
        value: int

    requests = []

    async def respond(request):
        body = json.loads(request.content)
        assert body["model"] == "generated-model"
        requests.append(body)
        if "response_format" in body:
            assert len(requests) == 2
            assert body["response_format"]["type"] == "json_schema"
            assert body["stream"] is False
            message = {"role": "assistant", "content": '{"value":6}'}
            finish = "stop"
        else:
            assert len(requests) == 1
            assert body["stream"] is False
            assert len(body["tools"]) == 1
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": "generated-schema", "type": "function", "function": {
                    "name": body["tools"][0]["function"]["name"], "arguments": '{"value":6}'}}]}
            finish = "tool_calls"
        return httpx.Response(200, headers={"x-omniroute-model": "generated-structured",
                                           "x-omniroute-provider": "generated-provider"}, json={
            "id": "generated", "object": "chat.completion", "created": 0,
            "model": "generated-model", "choices": [{"index": 0, "finish_reason": finish,
                "message": {**message, "reasoning": "Generated structured reasoning"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client = factory.create_client(base_url="https://generated.invalid/v1",
                                       api_key="generated", http_client=transport)
        model = factory.create_model_provider(model="generated-model", max_tokens=100,
                                              temperature=0, client=client, tool_choice="auto")
        model.update_config(stream=False)
        with eval_host_lock() as fd:
            evidence = capture(fd)
            with evidence.capture(trace.get_tracer_provider()):
                result = await ask_structured(
                    model=model, prompt="Generated question", schema=GeneratedResult,
                    system_prompt="Generated instruction", timeout_seconds=5)
                parsed = [e async for e in model.structured_output(
                    GeneratedResult, [{"role": "user", "content": [{"text": "Generated parse"}]}])]
                assert parsed[-1]["output"].value == 6
        await client.close()
    assert json.loads(result.content) == {"value": 6}
    events = read_events(evidence.path)
    responses = [e for e in events if e["kind"] == "transport_response"]
    assert len(responses) == len(requests) == 2
    assert responses[-1]["response"]["choices"][0]["message"]["content"] == '{"value":6}'
    assert all(e["headers"]["x-omniroute-model"] == "generated-structured" for e in responses)
    assert validate_events(events)["status"] == "PASS"


async def test_review_judge_verdict_keeps_run_complete(evidence_root, monkeypatch, tmp_path):
    from types import SimpleNamespace

    from nora.subject.eval_evidence import read_events, validate_events
    from scripts.memory_graph_spike import Judges

    monkeypatch.setattr("scripts.memory_graph_spike.model_endpoint",
                        lambda path, purpose, model: ("", "", model))
    judges = Judges(SimpleNamespace(), ["generated-judge"], tmp_path / "generated.toml")

    async def borderline(model, instruction, payload):
        assert model == "generated-judge" and payload == {"generated": "borderline"}
        return json.dumps([{"criterion": "no_overreach_or_fabrication", "score": 0.5,
                            "confidence": 0.5, "rationale": "Generated ambiguity"}])

    monkeypatch.setattr(judges, "call", borderline)
    with eval_host_lock() as fd:
        evidence = capture(fd)
        with evidence.capture(trace.get_tracer_provider()):
            assert await judges.score({"generated": "borderline"}) == ["ERROR"]
    events = read_events(evidence.path)
    verdicts = [e for e in events if e["kind"] == "judge_verdict"]
    assert len(verdicts) == 1 and verdicts[0]["verdict"] == "REVIEW"
    assert verdicts[0]["reason"] == "Generated ambiguity"
    assert validate_events(events)["status"] == "PASS"


async def test_strip_detector_probes_are_not_dispatched_requests(evidence_root):
    from nora.subject.eval_evidence import read_events
    requests = []
    with eval_host_lock() as fd:
        evidence = capture(fd)
        with evidence.capture(trace.get_tracer_provider()):
            await model_round_trip(requests, sentinel="Generated reasoning", reasoning_prefill=True)
    events = read_events(evidence.path)
    recorded = [e for e in events if e.get("name") == "nora.model.request"]
    native = [event for row in events if row["kind"] == "span_finished"
              for event in row["events"] if event["name"] == "nora.model.request"]
    assert len(native) == len(recorded) == len(requests) == 2
    assert any(m.get("reasoning") == "Generated carried reasoning" for m in requests[0]["messages"])
    assert any(e["kind"] == "reasoning_carry" for e in events)


@pytest.mark.parametrize("name", ["nora.proposal.sources",
    "nora.session.instructions", "nora.session.started", "nora.session.terminal"])
def test_private_eval_events_never_attach_bodies_to_spans(evidence_root, name):
    from nora.obs.tracing import record_eval_event
    from nora.subject.eval_evidence import read_events
    sentinel = "GENERATED_SPAN_ABSENCE_SENTINEL"
    with eval_host_lock() as fd:
        evidence = capture(fd)
        with (evidence.capture(trace.get_tracer_provider()),
              trace.get_tracer(__name__).start_as_current_span("generated-event-sink")):
            record_eval_event(name, {"body": sentinel})
            # Session pairing matters only to the validator; keep both ends present.
            if name in {"nora.session.started", "nora.session.terminal"}:
                other = ("nora.session.terminal" if name.endswith("started")
                         else "nora.session.started")
                record_eval_event(other, {"body": "generated partner"})
    events = read_events(evidence.path)
    assert any(e.get("name") == name and e["attributes"]["body"] == sentinel for e in events)
    spans = [e for e in events if e["kind"] == "span_finished"]
    assert any(e["name"] == "generated-event-sink" for e in spans)
    assert not any(event["name"] == name for span in spans for event in span["events"])
    assert sentinel not in json.dumps(spans)


@pytest.mark.parametrize("cancel_before_first", [False, True])
async def test_cancelled_model_pass_has_its_own_complete_lifecycle(
        evidence_root, cancel_before_first):
    from strands.hooks import BeforeModelCallEvent, HookProvider

    from nora.agent.guards import ReplyGuard
    from nora.obs.metrics import Metrics
    from nora.subject.eval_evidence import read_events, validate_events

    class DenyModel(HookProvider):
        def register_hooks(self, registry, **kwargs):
            registry.add_callback(BeforeModelCallEvent, self.deny)

        def deny(self, event):
            event.cancel = "generated_policy_denial"

    executions = []
    requests = []

    @tool
    def generated_finish() -> str:
        """Finish the generated task."""
        executions.append("finished")
        return "generated_complete"

    async def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        assert not cancel_before_first, "a denied pass must never reach the transport"
        assert len(requests) == 1, "the terminal tool must suppress the continuation request"
        assert body["tools"][0]["function"]["name"] == "generated_finish"
        return httpx.Response(200, json={
            "id": "generated", "created": 0, "object": "chat.completion",
            "model": "generated-model", "choices": [{"index": 0, "finish_reason": "tool_calls",
                "message": {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "generated-terminal", "type": "function", "function": {
                        "name": "generated_finish", "arguments": "{}"}}]}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client = factory.create_client(base_url="https://generated.invalid/v1",
                                       api_key="generated", http_client=transport)
        model = factory.create_model_provider(model="generated-model", max_tokens=100,
                                              temperature=0, client=client, tool_choice="auto")
        model.update_config(stream=False)
        guard = ReplyGuard(conversation_id="generated", budgets={"generated_finish": 1},
                           terminal={"generated_finish"}, metrics=Metrics())
        with eval_host_lock() as fd:
            evidence = capture(fd)
            with evidence.capture(trace.get_tracer_provider()):
                agent = factory.create_agent(
                    model=model, system_prompt="Generated task", tools=[generated_finish],
                    pre_fill=[], guard=guard,
                    tool_hooks=(DenyModel(),) if cancel_before_first else (),
                    trace_attributes={}, retry=factory.build_retry_policy(timeout_seconds=5))
                result = await factory.invoke(agent, "Generated input", invocation_state={},
                                              limits=factory.build_limits(
                                                  turns=4, output_tokens=200, total_tokens=1000))
                assert result.stop_reason == "end_turn"
        await client.close()
    assert len(requests) == (0 if cancel_before_first else 1)
    assert executions == ([] if cancel_before_first else ["finished"])
    events = read_events(evidence.path)
    assert validate_events(events)["status"] == "PASS"
    cancelled = next(e for e in events if e["kind"] == "call_cancelled")
    attempt = cancelled["attempt_id"]
    starts = [e for e in events if e["kind"] == "call_started" and e["attempt_id"] == attempt]
    ends = [e for e in events if e["kind"] == "call_finished" and e["attempt_id"] == attempt]
    assert len(starts) == len(ends) == 1
    assert starts[0]["cancelled"]
    assert starts[0]["event_id"] != ends[0]["event_id"]
    assert starts[0]["call_id"] == ends[0]["call_id"]
    assert not any(e["kind"].startswith("transport_") and e["attempt_id"] == attempt
                   for e in events)
    assert sum(e["kind"] == "transport_started" for e in events) == len(requests)
    # The preceding completed call, when present, cannot vouch for this pass.
    attempts = {e["attempt_id"] for e in events if e["kind"] == "call_started"}
    assert len(attempts) == len(requests) + 1


@pytest.mark.parametrize("nested", [True, False], ids=["nested", "reuse"])
async def test_adverse_nested_and_reused_attribution(evidence_root, nested):
    from nora.subject.eval_evidence import validate_events
    from tests.integration.eval_observability_env import nested_or_reused

    def native_for(name, attempt_id):
        matches = [
            (span, event["attributes"]) for span in events if span["kind"] == "span_finished"
            for event in span["events"] if event["name"] == name
            and event["attributes"].get("attempt_id") == attempt_id
        ]
        assert len(matches) == 1, (name, attempt_id, matches)
        return matches[0]

    with eval_host_lock() as fd:
        evidence = capture(fd)
        with evidence.capture(trace.get_tracer_provider()):
            requests = await nested_or_reused(nested, adverse=True)
    events = rows(evidence)
    assert validate_events(events)["status"] == "PASS", validate_events(events)
    starts = [row for row in events if row["kind"] == "invocation_started"]
    first, second = (row["invocation_id"] for row in starts)

    retry = next(row for row in events if row["kind"] == "call_finished" and row["retry"])
    assert retry["invocation_id"] == first
    assert retry["error_type"] == "ModelThrottledException"
    span, native = native_for("call_finished", retry["attempt_id"])
    assert span["name"] == "execute_event_loop_cycle"
    for field in ("invocation_id", "attempt_id", "call_id", "retry", "error_type", "cancelled"):
        assert native.get(field) == retry.get(field), field
    transport_error = next(
        row for row in events if row["kind"] == "transport_finished"
        and row["attempt_id"] == retry["attempt_id"]
    )
    assert transport_error["error_type"] == "RateLimitError"
    retried = next(
        row for row in events if row["kind"] == "call_finished"
        and row["invocation_id"] == first and not row["retry"]
        and row["attempt_id"].startswith(first + ":0:")
    )
    assert retried["call_id"] == retry["call_id"]

    cancelled = next(row for row in events if row["kind"] == "call_cancelled")
    assert cancelled["invocation_id"] == second
    finish = next(
        row for row in events if row["kind"] == "call_finished"
        and row["attempt_id"] == cancelled["attempt_id"]
    )
    assert finish["cancelled"] is True
    _, native_finish = native_for("call_finished", finish["attempt_id"])
    for field in ("invocation_id", "attempt_id", "call_id", "retry", "error_type", "cancelled"):
        assert native_finish.get(field) == finish.get(field), field
    assert not any(
        row["kind"].startswith("transport_") and row["attempt_id"] == cancelled["attempt_id"]
        for row in events
    )

    veto = next(
        row for row in events if row["kind"] == "tool_started"
        and row.get("tool", {}).get("name") == "blocked"
    )
    assert veto["invocation_id"] == first
    assert veto["cancelled"] == "generated_adverse_veto"
    _, native_veto = native_for("tool_started", veto["attempt_id"])
    for field in ("invocation_id", "attempt_id", "cancelled"):
        assert native_veto.get(field) == veto.get(field), field
    assert json.loads(native_veto["tool"]) == veto["tool"]
    assert "blocked handler executed" not in json.dumps(requests)
    assert len(requests) == (6 if nested else 3)




@pytest.mark.parametrize("nested", [True, False], ids=["nested", "reuse"])
async def test_sdk_invocation_attribution_and_windows(evidence_root, nested):
    from nora.subject.eval_evidence import validate_events
    from scripts.cognition_loop.trajectory import terminal_response
    from tests.integration.eval_observability_env import nested_or_reused

    with eval_host_lock() as fd:
        evidence = capture(fd)
        with evidence.capture(trace.get_tracer_provider()):
            requests = await nested_or_reused(nested)
    events = rows(evidence)
    assert validate_events(events)["status"] == "PASS", validate_events(events)
    starts = [e for e in events if e["kind"] == "invocation_started"]
    assert len(starts) == 2 and len({e["invocation_id"] for e in starts}) == 2
    first, second = (e["invocation_id"] for e in starts)
    assert starts[0]["parent_invocation_id"] is None
    assert starts[1]["parent_invocation_id"] == (first if nested else None)
    spans = [row for row in events if row["kind"] == "span_finished"]
    if nested:
        assert len(requests) == 4
        tools = [e for e in events if e["kind"] in ("tool_started", "tool_finished")]
        assert [e["kind"] for e in tools] == ["tool_started", "tool_finished"]
        assert all(e["invocation_id"] == first for e in tools)
        assert tools[0]["attempt_id"] == tools[1]["attempt_id"]
        first_call = next(e for e in events if e["kind"] == "call_started")
        assert tools[0]["attempt_id"] == first_call["attempt_id"]
        child_call = next(e for e in events if e["kind"] == "call_started"
                          and e["invocation_id"] == second)
        assert child_call["attempt_id"].startswith(second + ":")
        raw = next(e for e in events if e["kind"] == "transport_response"
                   and e["response"]["choices"][0]["message"].get("content") == "tool raw answer")
        assert raw["invocation_id"] == first and raw["attempt_id"] != first_call["attempt_id"]
        raw_native = next(
            (span, event["attributes"]) for span in spans
            for event in span["events"] if event["name"] == "transport_response"
            and event["attributes"].get("attempt_id") == raw["attempt_id"]
        )
        assert raw_native[0]["name"] == "chat"
        terminal = terminal_response(events)
        assert terminal["status"] == "observed" and terminal["text"] == "parent answer"
        assert terminal["invocation_id"] == first
        assert terminal["attempt_id"] != first_call["attempt_id"]
    else:
        assert len(requests) == 2
        windows = [events[starts[i]["order"] - 1:starts[i + 1]["order"] - 1] if i == 0
                   else events[starts[i]["order"] - 1:] for i in range(2)]
        for i, window in enumerate(windows):
            terminal = terminal_response(window)
            assert terminal["status"] == "observed" and terminal["text"] == f"answer {i + 1}"
            assert terminal["invocation_id"] == (first, second)[i]
            assert all(e["invocation_id"] == (first, second)[i] for e in window
                       if e["kind"] in ("call_started", "call_finished", "transport_response"))

    for kind in ("call_started", "call_finished"):
        for hook in (e for e in events if e["kind"] == kind):
            matches = [(span, event["attributes"]) for span in spans
                       for event in span["events"] if event["name"] == kind
                       and event["attributes"].get("attempt_id") == hook["attempt_id"]]
            assert len(matches) == 1, (kind, hook["attempt_id"])
            span, native = matches[0]
            assert span["name"] == "execute_event_loop_cycle"
            for field in ("invocation_id", "attempt_id", "call_id", "retry", "error_type",
                          "cancelled"):
                if field in hook:
                    assert native.get(field) == hook.get(field), (kind, field)
            assert native["invocation_id"] == hook["invocation_id"]
            assert native["attempt_id"].startswith(native["invocation_id"] + ":")


async def test_stream_attempt_finalizes_on_dispatch_span_when_consumed_under_a_tool(evidence_root):
    from tests.integration.eval_observability_env import consume_split_body_under_tool

    evidence, wire, requests, chunks = await consume_split_body_under_tool()
    assert wire.closed
    assert [c.choices[0].delta.content for c in chunks] == ["first ", "second"]
    spans = {r["name"]: r for r in rows(evidence) if r["kind"] == "span_finished"}
    names = ["nora.model.request", "transport_started", "transport_response",
             "model_response_choice", "transport_finished"]
    events = [e for e in spans["chat"]["events"] if e["name"] in names]
    assert [e["name"] for e in events] == names[:3] + names[2:]
    assert not any(e["name"] in names for e in spans["execute_tool generated"]["events"])
    assert events[0]["attributes"]["nora.model.request.body"] == requests[0]
    assert events[-2]["attributes"]["content"] == "first second"
    assert events[-1]["attributes"]["status"] == 200
    assert events[-1]["attributes"]["body"] == b"".join(wire.parts).decode()
    assert spans["chat"]["end_time"] < spans["eval.run"]["end_time"]


async def test_canonical_judge_captures_one_physical_attempt(evidence_root):
    from tests.unit.test_canonical_judge import answer, completion, run_judge

    with eval_host_lock() as fd:
        evidence = capture(fd)
        with evidence.capture(trace.get_tracer_provider()):
            result, (request,) = await run_judge(completion(json.dumps(answer())))
    assert result.verdict == "met"
    events = rows(evidence)
    kinds = {"transport_started", "transport_response", "transport_finished"}
    transport = [e for e in events if e["kind"] in kinds]
    assert [e["kind"] for e in transport] == [
        "transport_started", "transport_response", "transport_finished"]
    assert len({e.get("transport_attempt_id") for e in transport}) == 1
    assert transport[1].get("headers", {}).get("x-omniroute-model") == result.served_model
    assert transport[2].get("status") == 200
    chat, = [r for r in events if r["kind"] == "span_finished" and r["name"] == "chat"]
    recorded, = [e for e in chat["events"] if e["name"] == "nora.model.request"]
    assert recorded["attributes"]["nora.model.request.body"] == request.content.decode()
    assert sum(e.get("name") == "nora.model.request" for e in events) == 1


@pytest.mark.parametrize(("headers", "expected"), [
    ({}, ("generated-served", "stream")),
    ({"x-omniroute-model": "generated-header"}, ("generated-header", "header")),
])
async def test_a_streamed_response_names_its_served_model_without_the_header(
    evidence_root, headers, expected,
):
    from pydantic import BaseModel

    from evals.receipt import subject_identities
    from nora.agent.structured import ask_structured
    from nora.subject.eval_evidence import read_events

    class GeneratedResult(BaseModel):
        value: int

    async def respond(request):
        body = json.loads(request.content)
        if "response_format" in body:
            return httpx.Response(200, headers={"x-omniroute-model": "generated-header"}, json={
                "id": "generated", "object": "chat.completion", "created": 0,
                "model": "generated-model", "choices": [{"index": 0, "finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"value":6}'}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}})
        delta = {"role": "assistant", "tool_calls": [{
            "index": 0, "id": "generated-schema", "type": "function", "function": {
                "name": body["tools"][0]["function"]["name"], "arguments": '{"value":6}'}}]}
        chunks = [
            {"id": "generated", "object": "chat.completion.chunk", "model": "keepalive",
             "choices": []},
            {"id": "generated", "object": "chat.completion.chunk", "model": "generated-served",
             "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {"id": "generated", "object": "chat.completion.chunk", "model": "generated-served",
             "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
             "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}},
        ]
        data = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks)
        return httpx.Response(200, headers={"content-type": "text/event-stream", **headers},
                              content=data + "data: [DONE]\n\n")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client = factory.create_client(base_url="https://generated.invalid/v1",
                                       api_key="generated", http_client=transport)
        model = factory.create_model_provider(model="generated-model", max_tokens=100,
                                              temperature=0, client=client, tool_choice="auto")
        with eval_host_lock() as fd:
            evidence = capture(fd)
            with evidence.capture(trace.get_tracer_provider()):
                await ask_structured(
                    model=model, prompt="Generated question", schema=GeneratedResult,
                    system_prompt="Generated instruction", timeout_seconds=5)
        await client.close()
    events = read_events(evidence.path)
    streamed = [e for e in events if e["kind"] == "transport_response"
                and e["response"].get("object") == "chat.completion.chunk"]
    assert streamed
    assert {(e["served_model"], e["served_source"]) for e in streamed} == {expected}
    assert {e["identity_availability"] for e in streamed} == {"observed"}
    assert expected[0] in subject_identities(events)
