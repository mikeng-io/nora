"""Behavioral tool routing through the production eval path and gateway."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from aiohttp import web
from opentelemetry import trace

from evals import backbone
from evals.__main__ import _run_one
from evals.cli import eval_parser
from evals.journey_cohort import bound_selection
from evals.measurement import BEHAVIORAL
from evals.scenarios import experiment_for, selected_cases
from evals.services import load_services
from nora.domain.models import NormalizedMessage
from nora.domain.run_budget import RunBudget, active_run_budget
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.engine import create_sql_engine
from nora.subject.environment import IsolatedServices
from nora.subject.eval_evidence import RunEvidence
from nora.subject.obtain import default_policy
from nora.subject.recorded_services import Playback
from nora.subject.sandbox import eval_host_lock


@pytest.fixture(autouse=True)
def no_private_pseudonym_map(monkeypatch):
    """The generated deployment uses the corpus id literally, not through a host map."""
    monkeypatch.delenv("NORA_EVAL_PSEUDONYM_MAP", raising=False)

CASE = "route_calculate"
MODEL = "nora"
NOW = 1789909891000
ROOM = "MuM4gROdh0/9GIRlOa9ckXgykZMkkNmZquM4gROdh08="


async def test_isolated_services_restore_only_their_own_environment_keys(monkeypatch):
    """A case patch owns its keys; it cannot resurrect a foreign deletion."""
    monkeypatch.setenv("NORA_EVAL_PSEUDONYM_MAP", "outside-map")
    async with IsolatedServices(database_url="sqlite://", applications={}):
        monkeypatch.delenv("NORA_EVAL_PSEUDONYM_MAP")
    assert "NORA_EVAL_PSEUDONYM_MAP" not in os.environ


def _sse(chunks):
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


def _completion(body, tool=None, args=None):
    model = body["model"]
    usage = {"prompt_tokens": 50, "completion_tokens": 5, "total_tokens": 55}
    if tool:
        call = {"id": "generated-call", "type": "function",
                "function": {"name": tool, "arguments": json.dumps(args)}}
        message = {"role": "assistant", "tool_calls": [call]}
        finish = "tool_calls"
    else:
        message = {"role": "assistant", "content": "<debrief />"}
        finish = "stop"
    if body.get("stream"):
        delta = dict(message)
        if tool:
            delta["tool_calls"] = [{"index": 0, **call}]
        chunks = [
            {"id": "generated", "object": "chat.completion.chunk", "model": model,
             "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {"id": "generated", "object": "chat.completion.chunk", "model": model,
             "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
            {"id": "generated", "object": "chat.completion.chunk", "model": model,
             "choices": [], "usage": usage},
        ]
        return 200, {"Content-Type": "text/event-stream"}, _sse(chunks).encode()
    return 200, {"Content-Type": "application/json"}, json.dumps({
        "id": "generated", "object": "chat.completion", "model": model, "created": 1,
        "choices": [{"index": 0, "finish_reason": finish, "message": message}],
        "usage": usage}).encode()


class GeneratedUpstream:
    """A real local OpenAI-shaped listener, scripted per draw."""

    def __init__(self):
        self.requests = []
        self.mode = "pass"
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                status, headers, payload = outer.answer(body)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def answer(self, body):
        if not body.get("tools"):
            return _completion(body)
        tool_messages = [m for m in body["messages"] if m.get("role") == "tool"]
        if not tool_messages:
            tool, args = {
                "pass": ("calculate", {"expression": "(3480 / 4)"}),
                "continuation": ("calculate", {"expression": "(3480 / 4)"}),
                "fail": ("where_is", {"person": "Miles"}),
                "refuse": ("web_fetch", {"url": "https://example.invalid/generated"}),
            }[self.mode]
            return _completion(body, tool, args)
        reply = {"text": "870蚊。"}
        if self.mode == "continuation" and len(tool_messages) == 1:
            reply["more"] = True
        return _completion(body, "send_reply", reply)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def routing_upstream():
    upstream = GeneratedUpstream()
    try:
        yield upstream
    finally:
        upstream.close()


@pytest.fixture
def local_non_model_services(monkeypatch):
    """Generated Signal-bridge behavior ahead of the empty positional recording."""
    actions = []
    original = Playback.applications

    async def action(request):
        body = await request.json()
        actions.append(body)
        return web.json_response({
            "action_id": body["action_id"], "state": "confirmed",
            "platform_ref": "generated-reply", "platform_ms": NOW + 1,
        })

    async def read(request):
        return web.json_response({
            "/v1/self": {"primary": "generated-self", "aliases": []},
            "/v1/health": {"ok": True},
        }[request.path])

    async def reads(request):
        body = await request.json()
        assert body.get("op") == "roster"
        return web.json_response({"available": True,
                                  "members": [{"number": "+852111"}],
                                  "observed_ms": NOW - 1000})

    def configure(service, app):
        if service == "bridge":
            for route in ("/v1/self", "/v1/health"):
                app.router.add_get(route, read)
            app.router.add_post("/v1/actions", action)
            app.router.add_post("/v1/reads", reads)

    monkeypatch.setattr(
        Playback, "applications", lambda self: original(self, before=configure))
    return actions


async def _seed_anchor(clean_pg_url, pg_template, tmp_path):
    from nora.subject import Knowledge
    from tests.sandbox_fixtures import seed_source

    await seed_source(
        clean_pg_url, tmp_path, Knowledge(transcript=("Generated earlier conversation",)),
        template=pg_template, room=("signal", ROOM), before_ms=NOW,
    )
    # The corpus anchor is one measured real-room instant; keep that row at the
    # exact timestamp while the production seed above owns the graph vectors.
    engine = create_sql_engine(clean_pg_url)
    try:
        row_id = await SqlRecordStore(engine).append(
            message=NormalizedMessage(
                "signal", ROOM, "group", "+852111", "Miles", NOW - 1000,
                "Generated earlier conversation", {}),
            person_id="miles_novak")
        from datetime import UTC, datetime

        import sqlalchemy as sa
        async with engine.begin() as conn:
            result = await conn.execute(sa.text(
                "UPDATE row_history SET recorded_at = :at "
                "WHERE table_name = 'messages' "
                "AND row_key = jsonb_build_object('id', CAST(:id AS integer))"),
                {"at": datetime.fromtimestamp((NOW - 1000) / 1000, UTC), "id": row_id})
            assert result.rowcount == 1
        from nora.infra.sql import history

        visible = 0
        async with engine.connect() as conn:
            async for batch in history.as_of(
                    conn, "messages", datetime.fromtimestamp(NOW / 1000, UTC)):
                visible += sum(
                    image.get("platform") == "signal" and image.get("conversation_id") == ROOM
                    for image in batch)
        assert visible == 1
    finally:
        await engine.dispose()


def _routing_services(tmp_path, upstream, label):
    path = tmp_path / f"services-{label}.json"
    path.write_text(json.dumps({"version": 1, "corpora": {"tool_selection": {CASE: {
        "kind": "routing_recording",
        "model_gateway": {"upstream": upstream.url, "models": [MODEL]},
        "external": {"version": 1,
                     "bindings": {"platforms.signal.base_url": "bridge"},
                     "services": {"bridge": []}},
    }}}}))
    return path, load_services(path)




def _overrides(upstream, *, search=False):
    overrides = {
        "platforms.signal.enabled": True,
        "platforms.signal.mode": "bridge",
        "relevance_gate.enabled": False,
        "participation.enabled": False,
        "llm.base_url": upstream.url,
        "llm.model": MODEL,
        "llm.defer_tools": False,
    }
    if search:
        overrides.update({"search.enabled": True, "search.provider": "tavily",
                          "search.fetch_provider": "tavily"})
    return overrides


def _bind_cli_selection(tmp_path, upstream, label, budget):
    path, services = _routing_services(tmp_path, upstream, label)
    args = eval_parser().parse_args([
        "tool_selection", "--measure", "behavioral", "--case", CASE,
        "--run-budget", str(budget), "--services", str(path),
    ])
    args.service_inputs = services
    assert bound_selection(args, ["tool_selection"], frozenset({CASE})) is None
    return args


def test_behavioral_selection_parser_reaches_the_gateway_recording_refusal(tmp_path):
    upstream = SimpleNamespace(url="http://127.0.0.1:9")
    path, service_inputs = _routing_services(tmp_path, upstream, "generated")
    args = eval_parser().parse_args([
        "tool_selection", "--measure", "behavioral", "--case", CASE,
        "--run-budget", "5", "--services", str(path),
    ])
    args.service_inputs = service_inputs
    from nora.subject.recorded_services import RecordedServices

    args.service_inputs.corpora["tool_selection"][CASE] = RecordedServices({
        "version": 1, "bindings": {"platforms.signal.base_url": "bridge"},
        "services": {"bridge": []},
    })
    with pytest.raises(ValueError, match="requires one gateway recording per selected case"):
        bound_selection(args, ["tool_selection"], frozenset({CASE}))


async def _draw(tmp_path, clean_pg_url, upstream, label, *, budget_text, search=False):
    args = _bind_cli_selection(tmp_path, upstream, label, budget_text)
    only = frozenset({CASE})
    experiment, task = experiment_for(
        "tool_selection", source_url=clean_pg_url, revocation_authority_url=clean_pg_url, only=only,
        services=args.service_inputs.corpora["tool_selection"],
        overrides=_overrides(upstream, search=search), measurement=BEHAVIORAL)
    backbone._prefill_capture()
    with eval_host_lock() as fd:
        evidence = RunEvidence(
            run_id=f"routing-{label}", lock_fd=fd,
            private_root=tmp_path / f"evidence-{label}", metadata={})
        budget = RunBudget(max_requests=int(budget_text), max_output_tokens=50000)
        token = active_run_budget.set(budget)
        report = None
        try:
            try:
                with evidence.capture(trace.get_tracer_provider()):
                    report = await experiment.run_evaluations_async(task=task, max_workers=1)
                    evidence.exit_code = 0
            except Exception as exc:
                from nora.subject.eval_evidence import EvidenceError

                if report is None or not isinstance(exc, EvidenceError):
                    raise
        finally:
            active_run_budget.reset(token)
    return experiment, report, evidence, budget


async def test_tool_selection_behavioral_route_crosses_the_bound_gateway(
        tmp_path, clean_pg_url, pg_template, routing_upstream,
        local_non_model_services, monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated")
    monkeypatch.setenv("TAVILY_API_KEY", "generated")
    upstream = routing_upstream
    deployment = tmp_path / "deployment"
    deployment.mkdir()
    (deployment / "identity.toml").write_text(
        '[persons.miles_novak]\nname = "Miles"\n'
        '[[persons.miles_novak.signal]]\nphone = "+852111"\n')
    (deployment / "policy.toml").write_text(default_policy(("signal", ROOM)))
    monkeypatch.setattr(backbone, "_DEPLOYMENT_DIR", deployment)
    await _seed_anchor(clean_pg_url, pg_template, tmp_path)
    assert selected_cases("tool_selection", only=frozenset({CASE}))[0].name == CASE

    upstream.mode = "pass"
    before = len(upstream.requests)
    _experiment, report, _evidence, budget = await _draw(
        tmp_path, clean_pg_url, upstream, "pass", budget_text="5")
    verdict = report.detailed_results[0][0]
    assert verdict.label == "PASS", verdict.reason
    assert len(upstream.requests) > before
    assert budget.requests == len(upstream.requests) - before
    assert all(body["model"] == MODEL for body in upstream.requests[before:])
    assert local_non_model_services, "the reply crossed the case-owned bridge"

    upstream.mode = "fail"
    before = len(upstream.requests)
    _experiment, report, _evidence, _budget = await _draw(
        tmp_path, clean_pg_url, upstream, "fail", budget_text="5")
    verdict = report.detailed_results[0][0]
    assert verdict.label == "FAIL", verdict.reason
    assert len(upstream.requests) > before

    upstream.mode = "pass"
    before = len(upstream.requests)
    _experiment, report, _evidence, budget = await _draw(
        tmp_path, clean_pg_url, upstream, "one-request", budget_text="1")
    assert len(upstream.requests) == before + 1
    assert budget.requests == 1
    verdict = report.detailed_results[0][0]
    assert verdict.label == "ERROR"

    upstream.mode = "refuse"
    _experiment, report, evidence, _budget = await _draw(
        tmp_path, clean_pg_url, upstream, "refuse", budget_text="5", search=True)
    verdict = report.detailed_results[0][0]
    assert verdict.label == "ERROR"
    retained = json.dumps((evidence.path / "events.jsonl").read_text())
    assert "external_dependency_not_isolated" in retained




async def _run_cli_draw(tmp_path, clean_pg_url, upstream, label, *, budget_text, search=False):
    args = _bind_cli_selection(tmp_path, upstream, label, budget_text)
    backbone._prefill_capture()
    with eval_host_lock() as fd:
        evidence = RunEvidence(
            run_id=f"receipt-{label}", lock_fd=fd,
            private_root=tmp_path / f"receipt-{label}", metadata={})
        budget = RunBudget(max_requests=int(budget_text), max_output_tokens=50000)
        token = active_run_budget.set(budget)
        output = io.StringIO()
        try:
            try:
                with evidence.capture(trace.get_tracer_provider()):
                    with contextlib.redirect_stdout(output):
                        await asyncio.to_thread(
                            _run_one, "tool_selection", source_url=clean_pg_url,
                            revocation_authority_url=clean_pg_url,
                            judge=None, sample=1, only=frozenset({CASE}),
                            subject_overrides=_overrides(upstream, search=search),
                            services=args.service_inputs.corpora["tool_selection"],
                            measurement=BEHAVIORAL)
                    evidence.exit_code = 0
            except Exception as exc:
                from nora.subject.eval_evidence import EvidenceError

                retained = evidence.path / "corpus-tool_selection.json"
                if not isinstance(exc, EvidenceError) or not retained.exists():
                    raise
        finally:
            active_run_budget.reset(token)
    retained = json.loads((evidence.path / "corpus-tool_selection.json").read_text())
    return output.getvalue(), retained


async def test_tool_selection_behavioral_receipt_preserves_route_verdicts(
        tmp_path, clean_pg_url, pg_template, routing_upstream,
        local_non_model_services, monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated")
    monkeypatch.setenv("TAVILY_API_KEY", "generated")
    deployment = tmp_path / "deployment-receipt"
    deployment.mkdir()
    (deployment / "identity.toml").write_text(
        '[persons.miles_novak]\nname = "Miles"\n'
        '[[persons.miles_novak.signal]]\nphone = "+852111"\n')
    (deployment / "policy.toml").write_text(default_policy(("signal", ROOM)))
    monkeypatch.setattr(backbone, "_DEPLOYMENT_DIR", deployment)
    await _seed_anchor(clean_pg_url, pg_template, tmp_path)
    upstream = routing_upstream

    for mode, label, budget, search in (
            ("pass", "pass", "5", False), ("fail", "fail", "5", False),
            ("pass", "budget", "1", False), ("continuation", "spent", "2", False),
            ("refuse", "refused", "5", True)):
        upstream.mode = mode
        before_actions = len(local_non_model_services)
        cli, retained = await _run_cli_draw(
            tmp_path, clean_pg_url, upstream, label,
            budget_text=budget, search=search)
        rows = [row for case in retained["report"]["detailed_results"] for row in case]
        assert len(rows) == 1
        verdict = rows[0]["label"]
        reason = rows[0]["reason"] or ""
        if label in {"pass", "fail"}:
            assert verdict == label.upper(), (label, verdict, reason)
            assert verdict in cli and reason in cli
        else:
            assert verdict == "ERROR", (label, verdict, reason)
            cause = ("run budget: model requests" if label in {"budget", "spent"}
                     else "external_dependency_not_isolated")
            assert cause in reason
            assert cause in cli
            if label == "spent":
                assert any(
                    "870蚊。" in json.dumps(action, ensure_ascii=False)
                    for action in local_non_model_services[before_actions:])
        assert verdict in json.dumps(retained)
