"""A world answers by request shape, logs every arrival and refuses closed."""

from __future__ import annotations

from tempfile import TemporaryFile

import aiohttp
import pytest
from opentelemetry.sdk.trace import TracerProvider

from nora.subject.case_world import CaseWorld
from nora.subject.environment import BoundaryEvidenceError, UnavailableHit
from nora.subject.eval_evidence import EvidenceError, RunEvidence, read_events

OWN_ACCOUNTS, QUERIES = "/v1/platform/own-accounts", "/v1/platform/queries"


def her_account(account: str) -> dict:
    """The bridge's whole answer to who she is there."""
    return {"outcome": "ok", "when": "2026-01-01T00:00:00Z", "payload": {
        "items": [{"id": account, "name": None, "accounts": [account]}],
        "next_cursor": None, "complete": True}}


def _world(rows):
    return CaseWorld({
        "bindings": {"platforms.signal.base_url": "bridge"},
        "endpoints": {"bridge": rows},
    })


def _rows():
    return [
        {"method": "GET", "path": OWN_ACCOUNTS,
         "response": {"status": 200, "json": her_account("+85290000001")}},
        {"method": "POST", "path": QUERIES, "match": {"collection": "members"},
         "response": {"status": 200, "json": {
             "available": True, "members": ["+852111"], "observed_ms": 1}}},
        {"method": "POST", "path": QUERIES, "match": {"collection": "rooms"},
         "response": {"status": 200, "json": {"available": True, "name": "generated"}}},
    ]


async def test_a_world_row_answers_repeated_and_reordered_requests():
    plan = _world(_rows())
    async with plan.open("sqlite://") as env, aiohttp.ClientSession() as client:
        base = env.urls["platforms.signal.base_url"]
        expected = {
            "rooms": {"available": True, "name": "generated"},
            "members": {"available": True, "members": ["+852111"], "observed_ms": 1},
        }
        for asked in ("rooms", "members", "rooms", "members"):
            async with client.post(base + QUERIES, json={"collection": asked}) as response:
                assert response.status == 200
                assert await response.json() == expected[asked]
        for _ in range(2):
            async with client.get(base + OWN_ACCOUNTS) as response:
                assert response.status == 200
                assert (await response.json())["payload"]["items"][0]["id"] == "+85290000001"
        env.check()


async def test_each_binding_logs_the_requests_that_arrive_through_it():
    plan = CaseWorld({
        "bindings": {
            "platforms.signal.base_url": "bridge",
            "platforms.discord.base_url": "bridge",
        },
        "endpoints": {"bridge": [
            {"method": "GET", "path": "/probe",
             "response": {"status": 200, "json": {"ok": True}}},
        ]},
    })
    async with plan.open("sqlite://") as env, aiohttp.ClientSession() as client:
        for binding in ("platforms.discord.base_url", "platforms.signal.base_url"):
            async with client.get(env.urls[binding] + "/probe") as response:
                assert response.status == 200
                assert await response.json() == {"ok": True}
        env.check()
    assert plan.request_log == [
        {"binding": "platforms.discord.base_url", "method": "GET",
         "path": "/probe", "body_keys": []},
        {"binding": "platforms.signal.base_url", "method": "GET",
         "path": "/probe", "body_keys": []},
    ]


async def test_an_unreached_world_row_is_not_an_error():
    rows = [*_rows(), {"method": "GET", "path": "/never-reached",
                       "response": {"status": 200, "json": {}}}]
    async with _world(rows).open("sqlite://") as env, aiohttp.ClientSession() as client:
        base = env.urls["platforms.signal.base_url"]
        async with client.get(base + OWN_ACCOUNTS) as response:
            assert response.status == 200
        env.check()


async def test_the_request_log_keeps_a_body_refused_for_size():
    rows = [{"method": "POST", "path": QUERIES,
             "response": {"status": 200, "json": {"ok": True}}}]
    plan = _world(rows)
    async with plan.open("sqlite://") as env, aiohttp.ClientSession() as client:
        base = env.urls["platforms.signal.base_url"]
        async with client.post(
                base + QUERIES, json={"padding": "x" * (1024 * 1024)}) as response:
            assert response.status == 413
        env.check()
    assert plan.request_log == [{
        "binding": "platforms.signal.base_url", "method": "POST",
        "path": QUERIES, "body_keys": []}]


async def test_a_body_outside_match_is_refused():
    with pytest.raises(EvidenceError, match="external_response_not_recorded"):
        async with _world(_rows()).open("sqlite://") as env, aiohttp.ClientSession() as client:
            base = env.urls["platforms.signal.base_url"]
            async with client.post(base + QUERIES, json={"collection": "activity"}) as response:
                assert response.status == 500
            async with client.post(base + QUERIES, json={"collection": "members"}) as response:
                assert response.status == 200


async def test_unavailable_records_a_typed_hit_and_event_without_a_denial(tmp_path):
    reason = "the rehearsal has no roster evidence"
    rows = [{"method": "POST", "path": QUERIES, "match": {"collection": "members"},
             "unavailable": reason}]
    plan = _world(rows)
    with TemporaryFile() as lock:
        evidence = RunEvidence(run_id="generated-world", metadata={}, lock_fd=lock.fileno(),
                               private_root=tmp_path / "evidence")
        with evidence.capture(TracerProvider()):
            async with plan.open("sqlite://") as env, aiohttp.ClientSession() as client:
                base = env.urls["platforms.signal.base_url"]
                async with client.post(
                        base + QUERIES,
                        json={"collection": "members", "room": "g1"}) as response:
                    assert response.status == 503
                assert env.world.unavailable_hits == (
                    UnavailableHit("bridge", "POST", QUERIES, reason),
                )
                assert env.denied == []
                env.check()
            evidence.exit_code = 0
    events = [row for row in read_events(evidence.path) if row["kind"] == "world.unavailable"]
    assert len(events) == 1
    envelope = {"kind", "run_id", "case_id", "time_ns", "trace_id", "span_id", "order", "event_id"}
    assert {key: item for key, item in events[0].items() if key not in envelope} == {
        "service": "bridge", "method": "POST", "path": QUERIES, "reason": reason,
    }
    assert plan.request_log == [{
        "binding": "platforms.signal.base_url", "method": "POST",
        "path": QUERIES, "body_keys": ["collection", "room"]}]


@pytest.mark.parametrize("status", [400, 529, 599])
async def test_outage_serves_its_declared_status_without_a_boundary_error(status):
    plan = _world([{"method": "GET", "path": "/outage", "outage": status}])
    async with plan.open("sqlite://") as env, aiohttp.ClientSession() as client:
        async with client.get(env.urls["platforms.signal.base_url"] + "/outage") as response:
            assert response.status == status
        assert env.world.unavailable_hits == ()
        env.check()


@pytest.mark.parametrize("status", [399, 600, True, "503"])
def test_outage_requires_an_integer_error_status(status):
    with pytest.raises(ValueError, match="invalid world outage status"):
        _world([{"method": "GET", "path": "/outage", "outage": status}])


async def test_exit_promotion_chains_the_boundary_cause_over_an_escaping_exception():
    plan = _world(_rows())
    fault = LookupError("generated non-boundary failure")
    with pytest.raises(BoundaryEvidenceError) as raised:
        async with plan.open("sqlite://") as env, aiohttp.ClientSession() as client:
            base = env.urls["platforms.signal.base_url"]
            async with client.post(base + QUERIES, json={"collection": "undeclared"}) as response:
                assert response.status == 500
            with pytest.raises(BoundaryEvidenceError, match="external_response_not_recorded"):
                env.check()
            raise fault
    assert raised.value.boundary_causes == ("external_response_not_recorded",)
    assert raised.value.__cause__ is fault


def test_exception_text_is_not_a_boundary_cause():
    from evals.results import task_error

    result = task_error(
        ValueError("generated failure; external_response_unavailable"), "sqlite://")
    states = {row.name: row.state for row in result["environment_state"]}
    assert states["nora.effects"]["cause"] == "subject_execution_failed"


# ---- the production journey task's typed boundary causes --------------------


