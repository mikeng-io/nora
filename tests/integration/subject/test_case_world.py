"""A world answers by request shape, logs every arrival and refuses closed."""

from __future__ import annotations

import asyncio

import aiohttp
import pytest

from nora.subject.case_world import CaseWorld
from nora.subject.eval_evidence import EvidenceError


def _world(rows):
    return CaseWorld({
        "bindings": {"platforms.signal.base_url": "bridge"},
        "endpoints": {"bridge": rows},
    })


def _rows():
    return [
        {"method": "GET", "path": "/v1/self",
         "response": {"status": 200, "json": {"primary": "+85290000001", "aliases": []}}},
        {"method": "POST", "path": "/v1/reads", "match": {"op": "roster"},
         "response": {"status": 200, "json": {
             "available": True, "members": ["+852111"], "observed_ms": 1}}},
        {"method": "POST", "path": "/v1/reads", "match": {"op": "profile"},
         "response": {"status": 200, "json": {"available": True, "name": "generated"}}},
    ]


async def test_a_world_row_answers_repeated_and_reordered_requests():
    plan = _world(_rows())
    async with plan.open("sqlite://") as env, aiohttp.ClientSession() as client:
        base = env.urls["platforms.signal.base_url"]
        for op in ("profile", "roster", "profile", "roster"):
            async with client.post(base + "/v1/reads", json={"op": op}) as response:
                assert response.status == 200
                assert (await response.json())["available"] is True
        for _ in range(2):
            async with client.get(base + "/v1/self") as response:
                assert response.status == 200
                assert (await response.json())["primary"] == "+85290000001"
        env.check()


async def test_an_unreached_world_row_is_not_an_error():
    rows = [*_rows(), {"method": "GET", "path": "/never-reached",
                       "response": {"status": 200, "json": {}}}]
    async with _world(rows).open("sqlite://") as env, aiohttp.ClientSession() as client:
        base = env.urls["platforms.signal.base_url"]
        async with client.get(base + "/v1/self") as response:
            assert response.status == 200
        env.check()


async def test_a_body_outside_match_is_refused():
    with pytest.raises(EvidenceError, match="external_response_not_recorded"):
        async with _world(_rows()).open("sqlite://") as env, aiohttp.ClientSession() as client:
            base = env.urls["platforms.signal.base_url"]
            async with client.post(base + "/v1/reads", json={"op": "unknown"}) as response:
                assert response.status == 500
            async with client.post(base + "/v1/reads", json={"op": "roster"}) as response:
                assert response.status == 200


async def test_the_request_log_keeps_a_refused_request():
    rows = [{"method": "POST", "path": "/v1/reads", "match": {"op": "roster"},
             "unavailable": "the rehearsal has no roster evidence"}]
    plan = _world(rows)
    with pytest.raises(EvidenceError, match="external_response_unavailable"):
        async with plan.open("sqlite://") as env, aiohttp.ClientSession() as client:
            base = env.urls["platforms.signal.base_url"]
            async with client.post(
                    base + "/v1/reads",
                    json={"op": "roster", "params": {"conversation_id": "g1"}}) as response:
                assert response.status == 503
    assert plan.request_log == [{
        "binding": "platforms.signal.base_url", "method": "POST",
        "path": "/v1/reads", "body_keys": ["op", "params"]}]


# ---- the production journey task's typed boundary causes --------------------

def _journey_plan(steps):
    return {
        "version": 2,
        "expected_wakes": 0,
        "steps": steps,
        "expectations": [{"turn": 0, "polarity": "must", "kind": "behavior",
                          "text": "the generated turn is measured", "check": "generated"}],
        "judges": ["alpha", "beta"],
    }


def _journey_world(rows, *, overrides=None, room=("signal", "g1"), policy=None,
                   discord_rows=None):
    from nora.subject.journey_world import JourneyServices
    from nora.subject.obtain import _DEFAULT_IDENTITY, default_policy
    from nora.testing.causal_protocol import CAUSAL_TIMING

    bindings = {"platforms.signal.base_url": "bridge"}
    endpoints = {"bridge": rows}
    if discord_rows is not None:
        bindings["platforms.discord.base_url"] = "discord"
        endpoints["discord"] = discord_rows
    external = CaseWorld({"bindings": bindings, "endpoints": endpoints})
    return JourneyServices(
        policy=(policy if policy is not None else
                default_policy(room, unit="generated-unit") + "home_room = true\n"),
        room=room, identity=_DEFAULT_IDENTITY,
        overrides={
            "platforms.signal.mode": "bridge",
            "platforms.signal.enabled": True,
            "heartbeat.enabled": True,
            **CAUSAL_TIMING,
            **(overrides or {}),
        },
        judge_models=("alpha", "beta"), external=external)


def _self_row():
    return {"method": "GET", "path": "/v1/self",
            "response": {"status": 200, "json": {
                "platform": "signal", "primary": "+85290000001",
                "aliases": ["+85290000001"]}}}


async def _run_journey_cli(tmp_path, clean_pg_url, label, services, steps):
    import contextlib
    import io
    import json as json_mod

    from opentelemetry import trace

    from evals.__main__ import _run_one
    from evals.journey_cohort import load_cohort
    from nora.subject.eval_evidence import RunEvidence
    from nora.subject.sandbox import eval_host_lock

    cohort_path = tmp_path / f"cohort-{label}.json"
    cohort_path.write_text(json_mod.dumps({
        "version": 1, "judges": ["alpha", "beta"],
        "cases": [{"name": f"generated-{label}", "plan": _journey_plan(steps)}],
    }))
    cohort = load_cohort(cohort_path, corpus="autonomous_journey")
    from evals import backbone

    backbone._prefill_capture()
    with eval_host_lock() as fd:
        evidence = RunEvidence(
            run_id=f"world-{label}", lock_fd=fd,
            private_root=tmp_path / f"evidence-{label}", metadata={})
        output = io.StringIO()
        try:
            with evidence.capture(trace.get_tracer_provider()):
                with contextlib.redirect_stdout(output):
                    await asyncio.to_thread(
                        _run_one, "autonomous_journey", source_url=clean_pg_url,
                        judge=None, sample=1, only=frozenset({f"generated-{label}"}),
                        services={f"generated-{label}": services}, cohort=cohort)
                evidence.exit_code = 0
        except EvidenceError as exc:
            retained = evidence.path / "corpus-autonomous_journey.json"
            if str(exc) != "incomplete_record" or not retained.exists():
                raise
    retained = json_mod.loads(
        (evidence.path / "corpus-autonomous_journey.json").read_text())
    return output.getvalue(), retained, evidence


def _report_cause(retained):
    rows = [row for case in retained["report"]["detailed_results"] for row in case]
    assert len(rows) == 1
    case_row = retained["report"]["cases"][0]
    states = {row["name"]: row.get("state") for row in case_row["actual_environment_state"]}
    return rows[0], states


async def test_each_boundary_cause_reaches_the_report_and_cli(
        tmp_path, clean_pg_url, monkeypatch):
    """Generated journey cases through the real task: every typed boundary
    refusal survives task serialization, the retained report and CLI output."""
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "generated-token")
    monkeypatch.setenv("NORA_BRIDGE_TOKEN", "generated-token")
    import nora.platform.registry as registry

    monkeypatch.setattr(registry, "_BRIDGE_IDENTITY_WAIT_SECONDS", 0.2)
    send = {"send": "generated input", "tagged": True}
    healthy = [_self_row()]
    probes = []

    early_world = _journey_world([
        {"method": "GET", "path": "/v1/self", "unavailable": "no grounded identity"}
    ])
    probes.append(("early", "external_response_unavailable", early_world, [send]))

    missing_world = _journey_world(healthy, discord_rows=[], overrides={
        "platforms.discord.enabled": True,
        "platforms.discord.mode": "bridge",
    })
    probes.append(("missing", "external_response_not_recorded", missing_world, [send]))

    breach_world = _journey_world(healthy, overrides={
        "platforms.whatsapp.enabled": True,
        "platforms.whatsapp.mode": "bridge",
    })
    probes.append(("breach", "external_dependency_not_isolated", breach_world, [send]))

    precedence_world = _journey_world(healthy, discord_rows=[
        {"method": "GET", "path": "/v1/self", "unavailable": "no grounded discord identity"}
    ], overrides={
        "platforms.discord.enabled": True,
        "platforms.discord.mode": "bridge",
    })
    probes.append(("precedence", "external_response_unavailable", precedence_world, [send]))

    for label, cause, services, steps in probes:
        cli, retained, _evidence = await _run_journey_cli(
            tmp_path, clean_pg_url, label, services, steps)
        verdict, states = _report_cause(retained)
        assert verdict["label"] == "ERROR", (label, verdict)
        assert states["nora.effects"]["cause"] == cause, (label, states)
        assert cause in verdict["reason"], (label, verdict)
        assert cause in cli, (label, cli)
        assert "ERROR" in cli, (label, cli)
