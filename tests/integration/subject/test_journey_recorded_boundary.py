"""A `journey_world` plan's declared external recording serves the real
isolated boundary: historical memory/roster responses cross the real
dependency seam, generated responders are never installed to fill missing
history, and the case-owned action executor and daemon keep their real
routes ahead of the recording's catch-all. A missing, mismatched or unused
response fails closed — never a generated-empty fill, never a recorded
model dispatch or a recorded action receipt standing in for candidate
execution.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import aiohttp
import pytest
import sqlalchemy as sa

from evals.services import load_services
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import MESSAGES
from nora.subject.eval_evidence import EvidenceError
from nora.subject.journey_world import JourneyServices
from nora.subject.obtain import build_config, default_policy
from nora.subject.recorded_services import RecordedServices
from tests.integration.subject.test_case_world import OWN_ACCOUNTS, QUERIES, her_account


def _manifest(tmp_path, recording):
    """The parsed `journey_world` plan with its embedded version-1 recording."""
    manifest = {"version": 1, "corpora": {"autonomous_journey": {"the_outing": {
        "kind": "journey_world",
        "policy": default_policy(("signal", "g1"), unit="generated-unit"),
        "judges": ["alpha", "beta"],
        "external": recording}}}}
    path = tmp_path / "services.json"
    path.write_text(json.dumps(manifest))
    return load_services(path).corpora["autonomous_journey"]["the_outing"]


OPERATIONS = "/v1/platform/operations"
RECORDING = {
    "version": 1,
    "bindings": {"platforms.discord.base_url": "discord",
                 "platforms.signal.base_url": "bridge"},
    "services": {
        "discord": [{"method": "GET", "path": "/v1/groups",
                     "response": {"status": 200, "json": [
                         {"id": "generated-channel", "members": [["generated-user"]]}]}}],
        "bridge": [{"method": "GET", "path": OWN_ACCOUNTS,
                    "response": {"status": 200, "json": {
                        **her_account("+85290000001")}}},
                   {"method": "POST", "path": QUERIES,
                    "response": {"status": 200, "json": {
                        "outcome": "ok", "payload": {"items": [
                            {"id": "+852111"}, {"id": "+852222"}]}}}}],
    },
}


async def _pending_row(store: SqlBridgeStore) -> int:
    """A committed pending outbound audit row — `live_invocation` authority."""
    async with store._engine.begin() as conn:
        rid = (await conn.execute(sa.insert(MESSAGES).values(
            platform="signal", conversation_id="g1",
            conversation_type="group", sender_id="+85290000001", ts=1,
            body="pending body", is_nora=1, delivery_status="pending",
            raw_json=json.dumps({"tag_id": "generated-tag"}))
            .returning(MESSAGES.c.id))).scalar_one()
    return int(rid)


def _wire_actions(plan, env, database_url: str):
    """The real case-owned executor: a production store beside the case DB."""
    engine = create_sql_engine(database_url)
    store = SqlBridgeStore(engine)
    runtime = SimpleNamespace(
        store=store, readers=[SimpleNamespace(_account_key="default")])
    plan.wire_actions(runtime, env)
    return engine, store


def _send(action_id: str, rid: int, text: str = "generated reply") -> dict:
    return {"id": action_id, "kind": "send", "subject": "g1", "direct": False, "text": text,
            "authority": {"kind": "live_invocation", "id": str(rid)}}


async def test_the_declared_recording_serves_history_and_the_real_action_seam(
        clean_pg_url, evaluation_config, tmp_path, monkeypatch):
    """The manifest parses, the isolated boundary opens, and the configured
    dependency receives its declared nonempty roster responses while
    candidate actions still cross the real `DurableActionService` and daemon."""
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    plan = _manifest(tmp_path, RECORDING)
    async with plan.open(clean_pg_url) as env:
        assert env.guarded
        bound = env.bind_config(build_config(plan.subject_spec(
            clean_pg_url, env, workdir=tmp_path / "subject")))
        engine, store = _wire_actions(plan, env, clean_pg_url)
        try:
            rid = await _pending_row(store)
            async with aiohttp.ClientSession() as client:
                async with client.get(
                        bound.platforms.discord.base_url + "/v1/groups") as r:
                    assert r.status == 200
                    assert (await r.json()) == [
                        {"id": "generated-channel", "members": [["generated-user"]]}]
                async with client.get(
                        bound.platforms.signal.base_url + OWN_ACCOUNTS) as r:
                    assert r.status == 200
                    assert (await r.json())["payload"]["items"][0]["id"] == "+85290000001"
                async with client.post(
                        bound.platforms.signal.base_url + QUERIES,
                        json={"collection": "members", "room": "g1"}) as r:
                    assert r.status == 200
                    assert (await r.json())["payload"]["items"] == [
                        {"id": "+852111"}, {"id": "+852222"}]
                async with client.post(
                        bound.platforms.signal.base_url + OPERATIONS,
                        json=_send("generated-action-1", rid)) as r:
                    reply = await r.json()
        finally:
            await engine.dispose()
        assert (reply["payload"]["id"], reply["outcome"]) == (
            "generated-action-1", "complete")
        assert plan.daemon is not None and plan.daemon.rpc_calls == ["send"]
        env.check()


async def test_a_missing_response_fails_closed_never_a_generated_fill(
        clean_pg_url, evaluation_config, tmp_path, monkeypatch):
    """With the signal binding unbound the generated identity/roster reads
    are gone: the writes-only bridge answers 404 and the denial is a named
    error, even though the caller caught the HTTP failure."""
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    recording = {"version": 1, "bindings": {"platforms.discord.base_url": "discord"},
                 "services": {"discord": RECORDING["services"]["discord"]}}
    plan = _manifest(tmp_path, recording)
    with pytest.raises(EvidenceError, match="external_response_not_recorded"):
        async with plan.open(clean_pg_url) as env:
            signal = env.urls.get("platforms.signal.base_url")
            assert signal is not None, "the candidate action boundary is missing"
            engine, store = _wire_actions(plan, env, clean_pg_url)
            try:
                rid = await _pending_row(store)
                async with aiohttp.ClientSession() as client:
                    async with client.get(
                            env.urls["platforms.discord.base_url"] + "/v1/groups") as r:
                        assert r.status == 200
                    async with client.post(
                            signal + OPERATIONS,
                            json=_send("generated-action-3", rid)) as r:
                        reply = await r.json()
                        assert reply["outcome"] == "complete"
                    assert plan.daemon is not None and plan.daemon.rpc_calls == ["send"]
                    async with client.get(signal + OWN_ACCOUNTS) as r:
                        assert r.status == 404
                        assert "generated-self" not in await r.text()
                env.check()
            finally:
                await engine.dispose()


async def test_a_mismatched_request_is_a_named_error_after_the_caught_500(
        clean_pg_url, evaluation_config, tmp_path, monkeypatch):
    """A request the recording did not declare answers 500 and stays denied —
    consuming the declared row still fails closed at the boundary check."""
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    recording = {"version": 1, "bindings": {"platforms.signal.base_url": "bridge"},
                 "services": {"bridge": [RECORDING["services"]["bridge"][0]]}}
    plan = _manifest(tmp_path, recording)
    with pytest.raises(EvidenceError, match="external_response_not_recorded"):
        async with plan.open(clean_pg_url) as env:
            async with aiohttp.ClientSession() as client:
                signal = env.urls["platforms.signal.base_url"]
                async with client.get(signal + "/v1/no-such-read") as r:
                    assert r.status == 500
                async with client.get(signal + OWN_ACCOUNTS) as r:
                    assert r.status == 200
                    assert (await r.json())["payload"]["items"][0]["id"] == "+85290000001"
            env.check()


async def test_a_recorded_action_receipt_cannot_stand_in_for_execution(
        clean_pg_url, evaluation_config, tmp_path, monkeypatch):
    """A row declaring the operations is unreachable: the real route is
    claimed ahead of the recording, the real executor answers, and the
    unused recorded receipt is a named error at close."""
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    recording = {"version": 1,
                 "bindings": {"platforms.signal.base_url": "bridge"},
                 "services": {"bridge": [
                     {"method": "POST", "path": OPERATIONS,
                      "response": {"status": 200, "json": {
                          "outcome": "complete", "payload": {"id": "forged"}}}}]}}
    plan = _manifest(tmp_path, recording)
    with pytest.raises(EvidenceError, match="external_response_not_consumed"):
        async with plan.open(clean_pg_url) as env:
            engine, store = _wire_actions(plan, env, clean_pg_url)
            try:
                rid = await _pending_row(store)
                async with aiohttp.ClientSession() as client, client.post(
                        env.urls["platforms.signal.base_url"] + OPERATIONS,
                        json=_send("generated-action-2", rid)) as r:
                    reply = await r.json()
            finally:
                await engine.dispose()
            # The production executor answered — the recorded receipt did not.
            assert (reply["payload"]["id"], reply["outcome"]) == (
                "generated-action-2", "complete")
            assert plan.daemon is not None and plan.daemon.rpc_calls == ["send"]


async def test_each_open_gets_independent_consumption_state(
        clean_pg_url, evaluation_config, tmp_path, monkeypatch):
    """A second open replays the same declared responses fresh — positions
    reset per opening, so an unconsumed remainder is still a named error."""
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    recording = {"version": 1,
                 "bindings": {"platforms.signal.base_url": "bridge"},
                 "services": {"bridge": RECORDING["services"]["bridge"]}}
    plan = _manifest(tmp_path, recording)
    async with plan.open(clean_pg_url) as env:
        async with aiohttp.ClientSession() as client:
            signal = env.urls["platforms.signal.base_url"]
            async with client.get(signal + OWN_ACCOUNTS) as r:
                assert r.status == 200
            async with client.post(
                    signal + QUERIES,
                    json={"collection": "members", "room": "g1"}) as r:
                assert r.status == 200
        env.check()
    with pytest.raises(EvidenceError, match="external_response_not_consumed"):
        async with plan.open(clean_pg_url) as env:
            async with aiohttp.ClientSession() as client:
                async with client.get(
                        env.urls["platforms.signal.base_url"] + OWN_ACCOUNTS) as r:
                    assert r.status == 200


async def test_repeatable_reads_leave_ordered_writes_single_use():
    health = {"method": "GET", "path": "/health", "repeatable": True,
              "response": {"status": 200, "json": {"ok": True}}}
    write = {"method": "POST", "path": "/update", "request_json": {"value": 7},
             "response": {"status": 201}}
    snapshot = RecordedServices({
        "version": 1, "bindings": {"platforms.discord.base_url": "recorded"},
        "services": {"recorded": [health, write]},
    })
    with pytest.raises(EvidenceError, match="external_response_not_recorded"):
        async with snapshot.open("sqlite://") as env, aiohttp.ClientSession() as client:
            base = env.urls["platforms.discord.base_url"]
            for _ in range(2):
                async with client.get(base + "/health") as response:
                    assert response.status == 200
                    assert await response.json() == {"ok": True}
            async with client.post(base + "/update", json={"value": 7}) as response:
                assert response.status == 201
            async with client.get(base + "/health") as response:
                assert response.status == 200
                assert await response.json() == {"ok": True}
            env.check()
            async with client.post(base + "/update", json={"value": 7}) as response:
                assert response.status == 500


def test_a_write_cannot_be_declared_repeatable():
    with pytest.raises(ValueError, match="bodyless GET"):
        RecordedServices({
            "version": 1, "bindings": {"platforms.discord.base_url": "recorded"},
            "services": {"recorded": [
                {"method": "POST", "path": "/update", "repeatable": True,
                 "response": {"status": 201}},
            ]},
        })


def test_a_recording_cannot_claim_the_model_boundary():
    """Constructed directly or via the manifest, model dispatch bindings are
    refused: subject and judge aliases never become recorded playback."""
    for binding in ("llm.base_url", "providers.judge.base_url"):
        recording = RecordedServices({"version": 1,
                                      "bindings": {binding: "model"},
                                      "services": {"model": []}})
        with pytest.raises(ValueError, match="model dispatch"):
            JourneyServices(policy="[rooms]\nallow = []", external=recording)


async def test_explicit_generated_bindings_survive_additional_recorded_services(
    clean_pg_url, evaluation_config, tmp_path, monkeypatch
):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    manifest = {
        "version": 1,
        "corpora": {
            "autonomous_journey": {
                "outing": {
                    "kind": "journey_world",
                    "policy": default_policy(("signal", "g1")),
                    "judges": ["alpha", "beta"],
                    "generated_bindings": ["platforms.signal.base_url"],
                    "external": {
                        "version": 1,
                        "bindings": {"platforms.discord.base_url": "discord"},
                        "services": {
                            "discord": [
                                {
                                    "method": "GET",
                                    "path": OWN_ACCOUNTS,
                                    "response": {
                                        "status": 200,
                                        "json": her_account("generated-discord"),
                                    },
                                }
                            ]
                        },
                    },
                }
            }
        },
    }
    path = tmp_path / "services.json"
    path.write_text(json.dumps(manifest))
    plan = load_services(path).corpora["autonomous_journey"]["outing"]
    with pytest.raises(EvidenceError, match="external_response_not_recorded"):
        async with plan.open(clean_pg_url) as env:
            async with aiohttp.ClientSession() as client:
                async with client.get(
                    env.urls["platforms.signal.base_url"] + OWN_ACCOUNTS
                ) as response:
                    assert (await response.json())["payload"]["items"][0]["id"] == "generated-self"
                async with client.get(
                    env.urls["platforms.discord.base_url"] + OWN_ACCOUNTS
                ) as response:
                    told = (await response.json())["payload"]["items"]
                    assert told[0]["id"] == "generated-discord"
                async with client.get(
                    env.urls["platforms.discord.base_url"] + "/undeclared"
                ) as response:
                    assert response.status == 500
            with pytest.raises(EvidenceError, match="external_response_not_recorded"):
                env.check()


@pytest.mark.parametrize(("bindings", "recorded"), [
    (("llm.base_url",), True),
    (("platforms.signal.base_url", "platforms.signal.base_url"), False),
    (("platforms.discord.base_url",), True), (("platforms.signal.base_url",), True),
])
def test_generated_bindings_cannot_claim_models_unknown_services_or_recordings(
        bindings, recorded):
    recording = RecordedServices({
        "version": 1, "bindings": {"platforms.signal.base_url": "bridge"},
        "services": {"bridge": []}}) if recorded else None
    with pytest.raises(ValueError, match="generated bindings"):
        JourneyServices(policy=default_policy(("signal", "g1")),
                        external=recording, generated_bindings=bindings)


async def test_recorded_discovery_resolves_its_owned_token_endpoint(example_config):
    recording = RecordedServices({
        "version": 1,
        "bindings": {"image_gen.xai.issuer_url": "issuer", "llm.base_url": "issuer"},
        "services": {"issuer": [
            {"method": "GET", "path": "/.well-known/openid-configuration",
             "response": {"status": 200,
                          "json": {"token_endpoint": "${service_origin}/oauth2/token"}}},
            {"method": "POST", "path": "/oauth2/token",
             "response": {"status": 200, "json": {"access_token": "generated-access"}}},
        ]},
    })
    async with recording.open("sqlite://") as env:
        cfg = env.bind_config(example_config)
        async with aiohttp.ClientSession() as client:
            async with client.get(cfg.image_gen.xai.issuer_url +
                                  "/.well-known/openid-configuration") as response:
                endpoint = (await response.json())["token_endpoint"]
            assert endpoint == env.urls["image_gen.xai.issuer_url"] + "/oauth2/token"
            async with client.post(endpoint) as response:
                assert (await response.json())["access_token"] == "generated-access"  # noqa: S105


@pytest.mark.parametrize("sink_fails", [False, True])
async def test_journey_spans_export_after_isolation_without_opening_the_sink(
    tmp_path, sink_fails,
):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from tempfile import TemporaryFile

    from opentelemetry import trace
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    from evals.backbone import _prefill_capture
    from nora.agent.telemetry import evaluation_export
    from nora.subject.environment import IsolatedServices
    from nora.subject.eval_evidence import RunEvidence

    payloads = []

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == "/v1/traces"
            payloads.append(ExportTraceServiceRequest.FromString(
                self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(400 if sink_fails and len(payloads) > 1 else 200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 14318), Collector)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    _prefill_capture()
    provider = trace.get_tracer_provider()
    export = evaluation_export({"enabled": True, "exporter": "otlp_http",
                                "endpoint": "http://127.0.0.1:14318/v1/traces"})
    try:
        with TemporaryFile() as lock:
            evidence = RunEvidence(run_id="generated-isolated-export", metadata={},
                                   lock_fd=lock.fileno(), private_root=tmp_path)
            from contextlib import nullcontext

            with (pytest.raises(EvidenceError, match="export unavailable")
                  if sink_fails else nullcontext(), evidence.capture(provider, export=export)):
                assert len(payloads) == 1, "the preflight must reach the real sink"
                async with IsolatedServices(database_url="sqlite://", applications={}) as env:
                    with provider.get_tracer(__name__).start_as_current_span("journey.stage"):
                        pass
                    assert not env.denied, "export attempted egress during isolated execution"
                    assert len(payloads) == 1, "stage export must wait for guard teardown"
                    assert not env.owns("http://127.0.0.1:14318/v1/traces")
                    env.check()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    spans = [s for p in payloads for r in p.resource_spans
             for scope in r.scope_spans for s in scope.spans]
    root, = [s for s in spans if s.name == "eval.run"]
    stage, = [s for s in spans if s.name == "journey.stage"]
    assert stage.parent_span_id == root.span_id
    assert stage.trace_id == root.trace_id


async def test_a_journey_world_serves_signal_reads_and_keeps_actions(
        clean_pg_url, tmp_path, monkeypatch):
    """One generated cohort case through `experiment_for` and its task: the
    world owns the Signal roster read, and the production journey opening
    wires the real action/RPC routes ahead of the world's catch-all."""
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    monkeypatch.setenv("NORA_BRIDGE_TOKEN", "generated-token")
    import nora.platform.registry as registry
    from nora.subject.obtain import _DEFAULT_IDENTITY
    from nora.testing.causal_protocol import CAUSAL_TIMING
    from tests.integration.subject.test_case_world import (
        _journey_world,
        _report_cause,
        _run_journey_cli,
        _self_row,
    )

    monkeypatch.setattr(registry, "_BRIDGE_IDENTITY_WAIT_SECONDS", 0.2)
    policy = (default_policy(("signal", "g1"), unit="generated-unit")
              .replace('persons = "*"', 'persons = ["miles_novak"]')
              + "home_room = true\nproactive = true\n")
    services = _journey_world([
        _self_row(),
        {"method": "GET", "path": "/v1/system/health",
         "response": {"status": 200, "json": {"outcome": "ok", "payload": {
             "items": [{"id": "session", "state": "ok"}], "next_cursor": None,
             "complete": True}}}},
        {"method": "POST", "path": QUERIES, "match": {"collection": "members"},
         "unavailable": "the rehearsal has no roster evidence"},
        {"method": "POST", "path": QUERIES, "match": {"collection": "rooms"},
         "unavailable": "the rehearsal has no roster evidence"},
    ], policy=policy, overrides={
        "cognition.quiet_seconds": 0.5,
        **CAUSAL_TIMING,
    })
    assert services.identity == _DEFAULT_IDENTITY
    steps = [{"send": "generated input", "tagged": True}]
    action_replies = []
    import dataclasses

    from evals.rebuilt.entry import ENTRY_POINTS

    port = ENTRY_POINTS["autonomous_journey"]
    drive = port.drive

    async def drive_then_act(*args, **kwargs):
        outcome = await drive(*args, **kwargs)
        subject = args[0]
        engine = create_sql_engine(subject.database_url)
        try:
            rid = await _pending_row(SqlBridgeStore(engine))
            async with aiohttp.ClientSession() as client:
                async with client.post(
                        subject.cfg.platforms.signal.base_url + QUERIES,
                        json={"collection": "members", "room": "g1"}) as response:
                    assert response.status == 503
                async with client.post(
                        subject.cfg.platforms.signal.base_url + OPERATIONS,
                        json=_send("generated-world-action", rid)) as response:
                    action_replies.append((response.status, await response.json()))
        finally:
            await engine.dispose()
        return outcome

    monkeypatch.setitem(
        ENTRY_POINTS, "autonomous_journey",
        dataclasses.replace(port, drive=drive_then_act))
    _cli, retained, _evidence = await _run_journey_cli(
        tmp_path, clean_pg_url, "actions", services, steps)
    verdict, states = _report_cause(retained)
    assert verdict["label"] == "ERROR", verdict
    assert states["nora.effects"]["cause"] == "external_response_unavailable", states
    log = services.external.request_log
    assert any(row["path"] == QUERIES for row in log), log
    assert any(row["path"] == OPERATIONS for row in log), log
    assert any(row["path"] == "/api/v1/rpc" for row in log), action_replies
    assert action_replies and action_replies[0][0] == 200, action_replies
    assert action_replies[0][1]["outcome"] == "complete", action_replies
    assert services.daemon is not None and services.daemon.rpc_calls == ["send"]
    assert services.daemon.groups == []


def test_a_journey_refuses_signal_in_both_generated_and_world():
    """The same disjointness positional playback has: generated Signal cannot
    silently override a binding the world declared."""
    from nora.subject.case_world import CaseWorld

    world = CaseWorld({
        "bindings": {"platforms.signal.base_url": "bridge"},
        "endpoints": {"bridge": []},
    })
    with pytest.raises(ValueError, match="generated bindings"):
        JourneyServices(policy=default_policy(("signal", "g1")), external=world,
                        generated_bindings=("platforms.signal.base_url",))


def test_a_behavioral_journey_refuses_a_world_with_generated_signal():
    """Even disjoint bindings refuse at preflight: a behavioral draw cannot
    pair world evidence with the generated bridge's hard-coded roster."""
    from evals.journey_cohort import bound_journey_services
    from evals.measurement import BEHAVIORAL
    from nora.subject.case_world import CaseWorld
    from nora.subject.model_gateway import ModelGateway

    world = CaseWorld({
        "bindings": {"platforms.discord.base_url": "discord"},
        "endpoints": {"discord": []},
    })
    gateway = ModelGateway(upstream="http://127.0.0.1:9/v1",
                           models=frozenset({"nora", "alpha", "beta"}))
    plan = JourneyServices(
        policy=default_policy(("signal", "g1")), judge_models=("alpha", "beta"),
        model_gateway=gateway, external=world,
        generated_bindings=("platforms.signal.base_url",))
    case = SimpleNamespace(name="generated-behavioral")
    with pytest.raises(ValueError, match="generated Signal"):
        bound_journey_services("autonomous_journey", [case],
                               {"generated-behavioral": plan},
                               judges=("alpha", "beta"), measurement=BEHAVIORAL)
