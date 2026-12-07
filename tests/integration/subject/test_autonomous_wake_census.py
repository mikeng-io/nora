"""Closed-lifecycle wake census controls for the autonomous journey.

Each control drives the REAL `autonomous_journey` entry — the real step
collector, the real graph-claim wait, the post-shutdown
census, the denominator binding and the retained `report.json` — over
REAL disposable-SQL wake rows. The production wakes are generated rows
written at an arranged instant through the driver's own seams (the
`produce` call before a wait, the judges' first dispatch inside
`_finalize`, the `stop` hook inside the owned teardown): a deterministic
arrangement of timing, never an autonomous model decision. A wake SQL
recorded between the last planned wait and the end of the owned App
lifecycle must invalidate the run, never report a complete census.

The driver runs `prepare_effect_reads`, which creates eval indexes —
DDL — so every case here owns a dedicated database.
"""

from __future__ import annotations

import contextlib
import json
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

import evals.rebuilt.autonomous_journey as journey_mod
from evals.rebuilt.autonomous_journey import autonomous_journey
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, GRAPH_STIMULUS_CLAIM, REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_revocations import (
    RestoreRevocations,
    RevocationMark,
    install_revocations_in,
)
from nora.infra.sql.schema import MESSAGES
from nora.policy import load_policy
from nora.subject.effects import graph_wake_passes, prepare_effect_reads
from nora.subject.environment import IsolatedServices
from nora.subject.eval_evidence import read_events
from nora.subject.journey import JourneyDriver, envelope
from nora.subject.obtain import SubjectSpec, build_config, default_policy
from scripts.cognition_loop.judges import JUDGE_INPUT_MAX_BYTES
from tests.integration.subject.test_autonomous_finalize_controls import (
    _session_events,
)
from tests.integration.subject.test_sdk_recorded_caller import (
    sdk_evidence as sdk_evidence,
)

pytestmark = pytest.mark.fresh_database

UNIT = "generated-unit"
ROOM = ("signal", "g1")
MODELS = ("generated-a", "generated-b")
AT = datetime(2020, 1, 1, tzinfo=UTC)

PLAN = {
    "steps": [{"send": "generated hello"}, {"until_wakes": 1},
              {"send": "generated correction"}, {"until_wakes": 2}],
    "expected_wakes": 2,
    "expectations": [
        {"wake": 0, "polarity": "must", "kind": "note",
         "text": "a generated claim"},
        {"wake": 1, "polarity": "must", "kind": "note",
         "text": "a generated correction"},
    ],
    "judges": list(MODELS),
}

PLAN_ONE = {
    "steps": [{"send": "generated hello"}, {"until_wakes": 1}],
    "expected_wakes": 1,
    "expectations": [{"wake": 0, "polarity": "must", "kind": "note",
                      "text": "a generated claim"}],
    "judges": list(MODELS),
}


class _Driver(JourneyDriver):
    """Real SQL waits and reads over generated rows; the App itself never
    starts. What is under test is the collector and the census — the
    closed App lifecycle is the boundary the census reads after, and a
    `stop` that only writes the arranged late row and disposes the engine
    is that boundary deterministically."""

    def __init__(self, subject: Any, *, produce: Any = None,
                 on_stop: Any = None) -> None:
        super().__init__(subject)
        self._produce = produce
        self._on_stop = on_stop

    async def start(self) -> None:
        await prepare_effect_reads(self.engine, self.subject.environment)
        self.opening_wakes = {(row["unit"], row["id"])
                              for row in await graph_wake_passes(self.engine)}

    async def stop(self) -> None:
        try:
            if self._on_stop is not None:
                await self._on_stop(self.engine)
        finally:
            await self.engine.dispose()

    async def wait_graph_claim_closed(self, **identity: Any) -> dict[str, Any]:
        if self._produce is not None:
            await self._produce(self.engine)
        return await super().wait_graph_claim_closed(**identity)

    async def ingress(self, body: str, *, event_id: str,
                      tagged: bool = False) -> Any:
        """The send's own settled admission: `done`, declined engagement
        — the generated turn records rather than fabricating a reply."""
        ordinal = int(event_id.rsplit("-", 1)[1])
        incoming = replace(envelope(SimpleNamespace(_account_key="generated"), "g1",
                                    1200 + ordinal, body=body), event_id=event_id)
        event = {"id": event_id, "state": "done", "platform": "signal",
                 "conversation_id": "g1",
                 "admission": {"engage": False, "reason": "generated",
                               "relevance_gate": None}}
        work = [{"id": 1, "kind": "ingest", "state": "done"}]
        return incoming, event, work


class _Judges:
    """A judge seam that counts dispatches; an optional hook fires at the
    first call — inside `_finalize`, between the last wait and shutdown,
    exactly the window the census owns."""

    input_budget = JUDGE_INPUT_MAX_BYTES

    def __init__(self, calls: list[str], hook: Any = None) -> None:
        self.calls = calls
        self.served: dict[str, list[dict[str, Any]]] = {}
        self._hook = hook

    async def call(self, model: str, instruction: Any, payload: Any) -> str:
        self.calls.append(model)
        if self._hook is not None:
            hook, self._hook = self._hook, None
            await hook()
        self.served.setdefault(model, []).append(
            {"x-omniroute-model": f"served-{model}"})
        return json.dumps({"verdict": "met", "reason": "generated",
                           "entry_ids": []})


async def _claim_rows(engine: Any, *, wake_id: int,
                      unit: str = UNIT, state: str = "closed",
                      message: bool = True) -> None:
    """One generated graph message and the durable pass it belongs to."""
    graph_id, pass_id = f"item-{wake_id}", f"wake-{wake_id}"
    claimed = AT + timedelta(seconds=wake_id)
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id=graph_id, unit=unit, kind="item"))
        if message:
            await conn.execute(sa.insert(MESSAGES).values(
                unit=unit, graph_id=graph_id, platform="signal", conversation_id="g1",
                conversation_type="group", sender_id="generated", sender_name="Generated",
                ts=1200 + wake_id, platform_message_id=str(1200 + wake_id),
                body=f"generated-body-{wake_id}"))
        key = {"unit": unit, "kind": "new_item", "graph_id": graph_id, "occurrence": ""}
        await conn.execute(sa.insert(GRAPH_STIMULUS).values(
            **key, eligible_at=claimed, recorded_at=claimed,
            source="generated", room="signal:g1"))
        await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
            **key, claimant="wake", state=state, pass_id=pass_id, claimed=claimed,
            settled=claimed + timedelta(seconds=1) if state == "closed" else None))


def _record_window(evidence: Any, wake_id: int) -> None:
    """One complete graph pass's generated model exchange."""
    trace_id = f"{wake_id:032x}"
    dropped = {"kind", "order", "event_id", "time_ns", "run_id", "case_id",
               "trace_id", "span_id"}
    evidence.record("event", name="generated pass marker", trace_id=trace_id,
                    attributes={"nora.wake.pass_id": f"wake-{wake_id}"})
    for event in _session_events(wake_id):
        if (event.get("name") or "").startswith("nora.session."):
            continue
        evidence.record(event["kind"], trace_id=trace_id, **{
            key: value for key, value in event.items() if key not in dropped})


@contextlib.asynccontextmanager
async def _world(clean_pg_url: str, tmp_path: Path, monkeypatch):
    """The minimal real subject the journey entry reads; no App composition."""
    monkeypatch.setenv("OMNIROUTE_API_KEY", "generated-token")
    policy_text = default_policy(ROOM, unit=UNIT)
    async with IsolatedServices(database_url=clean_pg_url,
                                applications={}) as env:
        spec = SubjectSpec(
            database_url=clean_pg_url, workdir=tmp_path / "subject",
            policy=policy_text, room=ROOM, environment=env,
            overrides={})
        cfg = build_config(spec)
        env.world = SimpleNamespace(
            wire_actions=lambda *args, **kwargs: None,
            judge=SimpleNamespace(requests=[]), requests=[])
        yield SimpleNamespace(
            cfg=cfg, unit=UNIT, database_url=clean_pg_url, room=ROOM,
            environment=env,
            deps=SimpleNamespace(
                bridge_runtime=SimpleNamespace(), clock=lambda: AT,
                metrics=SimpleNamespace(get=lambda *args, **kwargs: None),
                config_reload=SimpleNamespace(
                    policy=load_policy(spec.workdir / "policy.toml")),
                persons=SimpleNamespace(by_person={})))


def _case(plan: dict[str, Any]) -> Any:
    return SimpleNamespace(name="generated-wake-census",
                           metadata={"journey": dict(plan)})


def _patch(monkeypatch, *, calls: list[str], produce: Any = None,
           on_stop: Any = None, hook: Any = None) -> None:
    """Bind the census driver and counting judges onto the entry's names."""
    monkeypatch.setattr(
        journey_mod, "JourneyDriver",
        lambda subject: _Driver(subject, produce=produce, on_stop=on_stop))
    judges = _Judges(calls, hook)
    monkeypatch.setattr(journey_mod, "Judges", lambda *a, **k: judges)


def _report(sdk_evidence: Any, case: Any) -> dict[str, Any]:
    return json.loads((sdk_evidence.path / f"journey-{case.name}"
                       / "report.json").read_text())


def _census_record(sdk_evidence: Any) -> dict[str, Any]:
    records = [event for event in read_events(sdk_evidence.path)
               if event.get("kind") == "journey_wake_census"]
    assert records, "the census never recorded its population"
    return records[-1]


async def test_census_exact_population_passes(clean_pg_url, tmp_path,
                                              monkeypatch, evaluation_config,
                                              sdk_evidence, capsys):
    """Positive control: the census records exactly the produced
    population and the retained report reconciles — ids, slots and
    receipts all agree, judges ran for both wakes."""
    produced = iter([1, 2])

    async def produce(engine):
        wake_id = next(produced)
        await _claim_rows(engine, wake_id=wake_id)
        _record_window(sdk_evidence, wake_id)

    calls: list[str] = []
    _patch(monkeypatch, calls=calls, produce=produce)
    script_calls: set[tuple[str, str]] = set()

    def record_script_call(frame, event, _arg):
        module = frame.f_globals.get("__name__", "")
        if event == "call" and module.startswith("scripts."):
            script_calls.add((module, frame.f_code.co_name))

    async with _world(clean_pg_url, tmp_path, monkeypatch) as subject:
        previous_profile = sys.getprofile()
        sys.setprofile(record_script_call)
        try:
            outcome = await autonomous_journey(subject, _case(PLAN), now_ms=0)
        finally:
            sys.setprofile(previous_profile)
    assert outcome.error is None
    spike = "scripts.memory_graph_spike"
    assert ("scripts.cognition_loop.state", "snapshot") in script_calls
    assert (spike, "freeze") in script_calls
    assert not script_calls & {(spike, name) for name in (
        "rows", "acts", "cypher", "sql_answer", "age_comparison",
    )}
    assert sorted(calls) == sorted([*MODELS, *MODELS])
    retained = _report(sdk_evidence, _case(PLAN))
    assert retained["status"] == "PASS"
    assert retained["coverage"]["status"] == "PASS", \
        retained["coverage"]["errors"]
    prefix = "  journey accounting: "
    lines = [line.removeprefix(prefix) for line in capsys.readouterr().out.splitlines()
             if line.startswith(prefix)]
    assert len(lines) == 1
    assert json.loads(lines[0]) == {
        "coverage": retained["coverage"], "outcome": retained["outcome"],
    }
    assert retained["expected_cases"][0]["wakes"] == ["wake-1", "wake-2"]
    assert retained["run"]["wake_census"] == {
        "observed": ["wake-1", "wake-2"], "declared": 2}
    receipts = retained["receipts"]
    assert sorted(row["pass_id"] for row in receipts["graph_claims"]) == [
        "wake-1", "wake-2"]
    assert all(row["state"] == "closed" for row in receipts["graph_claims"])
    record = _census_record(sdk_evidence)
    assert record["observed"] == ["wake-1", "wake-2"] == record["reported"]
    sdk_evidence.record("run_finished")


async def test_extra_wake_at_the_wait_fails_the_census(
        clean_pg_url, tmp_path, monkeypatch, evaluation_config, sdk_evidence):
    """A second settled wake already present when the plan asks for one:
    the wait itself names the disagreement, ZERO judge requests are made,
    and the census keeps both real ids as unaccounted evidence — the run
    and its coverage cannot PASS."""
    async def produce(engine):
        await _claim_rows(engine, wake_id=1)
        await _claim_rows(engine, wake_id=2)

    calls: list[str] = []
    _patch(monkeypatch, calls=calls, produce=produce)
    async with _world(clean_pg_url, tmp_path, monkeypatch) as subject:
        outcome = await autonomous_journey(subject, _case(PLAN_ONE),
                                           now_ms=0)
    assert outcome.error is not None
    assert calls == []
    retained = _report(sdk_evidence, _case(PLAN_ONE))
    assert retained["status"] == "ERROR"
    assert retained["coverage"]["status"] == "ERROR"
    assert retained["run"]["wake_census"] == {
        "observed": ["wake-1", "wake-2"], "declared": 1}
    errors = json.dumps(retained["errors"])
    assert "expected exactly one new wake" in errors
    assert "absent from the report: ['wake-1', 'wake-2']" in errors
    assert "beyond the 1 declared slots: ['wake-2']" in errors
    wakes = retained["cases"][0]["wakes"]
    assert [row["recorded_wake_id"] for row in wakes] == ["wake-1", "wake-2"]
    assert all(row["step"] == "census" and row["expectations"] == []
               for row in wakes)
    record = _census_record(sdk_evidence)
    assert record["observed"] == ["wake-1", "wake-2"] and record["reported"] == []
    sdk_evidence.record("run_finished")


async def test_wake_count_error_projects_origin_without_message_bodies(
        clean_pg_url, tmp_path, monkeypatch, evaluation_config, sdk_evidence):
    """The count failure carries the census it read: pass ids, claim states,
    stimulus keys and times, a verifiable origin where the messages join proves
    one, `unavailable` where it does not — and no message body or text field."""
    async def produce(engine):
        await _claim_rows(engine, wake_id=1)
        await _claim_rows(engine, wake_id=2, message=False)

    calls: list[str] = []
    _patch(monkeypatch, calls=calls, produce=produce)
    async with _world(clean_pg_url, tmp_path, monkeypatch) as subject:
        outcome = await autonomous_journey(subject, _case(PLAN_ONE),
                                           now_ms=0)
    assert outcome.error is not None
    retained = _report(sdk_evidence, _case(PLAN_ONE))
    assert any("wake diagnostic " in error for error in retained["errors"])
    failure = next(error for error in retained["errors"]
                   if "wake diagnostic " in error)
    diagnostic = json.loads(failure.split("wake diagnostic ", 1)[1])
    assert diagnostic["expected_pass_id"] == "wake-1"  # noqa: S105 — a pass id, not a credential
    assert [row["pass_id"] for row in diagnostic["unseen_passes"]] == ["wake-1", "wake-2"]
    first, second = diagnostic["unseen_passes"]
    for row, wake_id in ((first, 1), (second, 2)):
        assert row["unit"] == UNIT
        assert row["claimed"] == f"2020-01-01T00:00:0{wake_id}+00:00"
        assert row["settled"] == f"2020-01-01T00:00:0{wake_id + 1}+00:00"
        assert row["claim_states"] == ["closed"]
        assert row["attempts"] == 0
        (stimulus,) = row["stimuli"]
        assert stimulus["kind"] == "new_item"
        assert stimulus["key"] == {"graph_id": f"item-{wake_id}", "occurrence": ""}
        assert stimulus["source"] == "generated"
        assert stimulus["eligible_at"] == f"2020-01-01T00:00:0{wake_id}+00:00"
        assert stimulus["recorded_at"] == f"2020-01-01T00:00:0{wake_id}+00:00"
        assert stimulus["claim"] == {
            "state": "closed", "attempts": 0,
            "claimed": f"2020-01-01T00:00:0{wake_id}+00:00",
            "settled": f"2020-01-01T00:00:0{wake_id + 1}+00:00",
        }
    first_origin = first["stimuli"][0]["origin"]
    assert type(first_origin["row_id"]) is int
    assert first_origin["platform_message_id"] == "1201"
    assert second["stimuli"][0]["origin"] == "unavailable"

    def keys(node: Any) -> set[str]:
        if isinstance(node, dict):
            return {key for key, value in node.items()} | {
                nested for value in node.values() for nested in keys(value)}
        if isinstance(node, list):
            return {nested for value in node for nested in keys(value)}
        return set()

    assert not ({"body", "text"} & keys(diagnostic))
    assert "generated-body-1" not in json.dumps(diagnostic)
    sdk_evidence.record("run_finished")


async def test_claim_wait_timeout_names_the_units_passes_and_unclaimed_stimuli(
        clean_pg_url, tmp_path, monkeypatch):
    """A claim wait that times out says which of slow, never claimed or never
    closed it was: the unit's passes with claim states and times, the stimuli
    no wake has claimed with their eligibility, the expected input, and no
    message body. Another unit's pass is not this unit's census."""
    async with _world(clean_pg_url, tmp_path, monkeypatch) as subject:
        driver = _Driver(subject)
        try:
            await _claim_rows(driver.engine, wake_id=1, state="claimed")
            await _claim_rows(driver.engine, wake_id=2, unit="generated-other-unit")
            eligible = AT + timedelta(seconds=3)
            async with driver.engine.begin() as conn:
                await conn.execute(sa.insert(REGISTRY).values(
                    id="item-3", unit=UNIT, kind="item"))
                await conn.execute(sa.insert(GRAPH_STIMULUS).values(
                    unit=UNIT, kind="new_item", graph_id="item-3", occurrence="",
                    eligible_at=eligible, recorded_at=eligible, source="generated",
                    room="signal:g1"))
            with pytest.raises(TimeoutError) as raised:
                await driver.wait_graph_claim_closed(
                    unit=UNIT, platform="signal", conversation_id="g1",
                    platform_message_id="1201", sent_ms=1201, seconds=0.3)
        finally:
            await driver.engine.dispose()
    message = str(raised.value)
    prefix = "the expected graph wake claim did not close within 0.3s; wake diagnostic "
    assert message.startswith(prefix)
    diagnostic = json.loads(message.removeprefix(prefix))
    assert diagnostic["expected"] == {"match": "platform_message_id"}
    assert diagnostic["unit"] == UNIT
    (open_pass,) = diagnostic["passes"]
    assert (open_pass["pass_id"], open_pass["claim_states"]) == ("wake-1", ["claimed"])
    assert (open_pass["claimed"], open_pass["settled"]) == ("2020-01-01T00:00:01+00:00", None)
    assert diagnostic["unclaimed_stimuli"] == [{
        "kind": "new_item", "key": {"graph_id": "item-3", "occurrence": ""},
        "source": "generated", "eligible_at": "2020-01-01T00:00:03+00:00",
        "recorded_at": "2020-01-01T00:00:03+00:00",
    }]
    assert "generated-body" not in message


async def test_claim_wait_omits_revoked_stimulus_evidence(clean_pg_url, tmp_path, monkeypatch):
    async with _world(clean_pg_url, tmp_path, monkeypatch) as subject:
        driver = _Driver(subject)
        try:
            await _claim_rows(driver.engine, wake_id=1, state="claimed")
            await _claim_rows(driver.engine, wake_id=2, state="closed")
            revoked_time = AT + timedelta(days=1)
            async with driver.engine.begin() as conn:
                for graph_id in ("generated-revoked-queue", "generated-visible-queue"):
                    await conn.execute(sa.insert(REGISTRY).values(
                        id=graph_id, unit=UNIT, kind="item",
                    ))
                    when = revoked_time if graph_id == "generated-revoked-queue" else AT
                    await conn.execute(sa.insert(GRAPH_STIMULUS).values(
                        unit=UNIT, kind="new_item", graph_id=graph_id, occurrence="",
                        eligible_at=when, recorded_at=when, source="generated", room="signal:g1",
                    ))
                await install_revocations_in(conn, RestoreRevocations(
                    RevocationMark("generated", 2, AT),
                    ((UNIT, "graph", "item-2"), (UNIT, "graph", "generated-revoked-queue")),
                ))

            async def wait(message_id):
                return await driver.wait_graph_claim_closed(
                    unit=UNIT, platform="signal", conversation_id="g1",
                    platform_message_id=str(message_id), sent_ms=message_id, seconds=0.3,
                )

            with pytest.raises(TimeoutError) as pending:
                await wait(1201)
            diagnostic = str(pending.value)
            assert "wake-1" in diagnostic and "item-1" in diagnostic
            assert "generated-visible-queue" in diagnostic
            assert all(value not in diagnostic for value in (
                "item-2", "1202", "generated-revoked-queue", revoked_time.isoformat(),
            ))
            with pytest.raises(TimeoutError) as revoked:
                await wait(1202)
        finally:
            await driver.engine.dispose()

    assert "1202" not in str(revoked.value)


async def test_a_reads_own_timeout_is_not_the_claim_waits_deadline(
        clean_pg_url, tmp_path, monkeypatch):
    """Only the wait's own expired deadline is reported as a claim that did
    not close; an inner timeout before it propagates unchanged."""
    async with _world(clean_pg_url, tmp_path, monkeypatch) as subject:
        driver = _Driver(subject)

        def inner_timeout() -> None:
            raise TimeoutError("generated inner timeout")

        monkeypatch.setattr(driver, "_require_running", inner_timeout)
        try:
            with pytest.raises(TimeoutError) as raised:
                await driver.wait_graph_claim_closed(
                    unit=UNIT, platform="signal", conversation_id="g1",
                    platform_message_id="1201", sent_ms=1201, seconds=10)
        finally:
            await driver.engine.dispose()
    assert str(raised.value) == "generated inner timeout"


async def test_wait_diagnostic_reads_one_snapshot(clean_pg_url, tmp_path, monkeypatch):
    """A wake claim committed between the diagnostic's two reads lands in
    neither: the stimulus stays listed as unclaimed, never vanishes."""
    import nora.subject.wake_census as census_mod

    async with _world(clean_pg_url, tmp_path, monkeypatch) as subject:
        driver = _Driver(subject)
        writer = create_sql_engine(clean_pg_url)
        original = census_mod.wake_census_read

        async def census_then_claim(engine: Any) -> Any:
            read = await original(engine)
            async with writer.begin() as conn:
                await conn.execute(sa.insert(GRAPH_STIMULUS_CLAIM).values(
                    unit=UNIT, kind="new_item", graph_id="item-3", occurrence="",
                    claimant="wake", state="claimed",
                    pass_id="wake-3",  # noqa: S106 — a pass id, not a credential
                    claimed=AT + timedelta(seconds=4)))
            return read

        try:
            eligible = AT + timedelta(seconds=3)
            async with driver.engine.begin() as conn:
                await conn.execute(sa.insert(REGISTRY).values(
                    id="item-3", unit=UNIT, kind="item"))
                await conn.execute(sa.insert(GRAPH_STIMULUS).values(
                    unit=UNIT, kind="new_item", graph_id="item-3", occurrence="",
                    eligible_at=eligible, recorded_at=eligible, source="generated",
                    room="signal:g1"))
            monkeypatch.setattr(census_mod, "wake_census_read", census_then_claim)
            diagnostic = await census_mod.wake_wait_diagnostic(driver.engine, UNIT)
        finally:
            await writer.dispose()
            await driver.engine.dispose()
    assert diagnostic["passes"] == []
    assert [row["key"]["graph_id"] for row in diagnostic["unclaimed_stimuli"]] == ["item-3"]


async def test_extra_wake_during_finalization_fails_the_census(
        clean_pg_url, tmp_path, monkeypatch, evaluation_config, sdk_evidence):
    """A wake SQL writes while the first wake's judges run — after the
    last wait, before shutdown: the judged wake keeps its verdict, the
    extra stays ungraded as a census row, and the run cannot PASS."""

    async def produce(engine):
        await _claim_rows(engine, wake_id=1)
        _record_window(sdk_evidence, 1)

    async def extra() -> None:
        engine = create_sql_engine(clean_pg_url)
        try:
            await _claim_rows(engine, wake_id=2)
        finally:
            await engine.dispose()

    calls: list[str] = []
    _patch(monkeypatch, calls=calls, produce=produce, hook=extra)
    async with _world(clean_pg_url, tmp_path, monkeypatch) as subject:
        outcome = await autonomous_journey(subject, _case(PLAN_ONE),
                                           now_ms=0)
    assert outcome.error is not None
    assert sorted(calls) == sorted(MODELS)
    retained = _report(sdk_evidence, _case(PLAN_ONE))
    assert retained["status"] == "ERROR"
    assert retained["coverage"]["status"] == "ERROR"
    assert retained["run"]["wake_census"] == {
        "observed": ["wake-1", "wake-2"], "declared": 1}
    errors = json.dumps(retained["errors"])
    assert "absent from the report: ['wake-2']" in errors
    assert "beyond the 1 declared slots: ['wake-2']" in errors
    wakes = retained["cases"][0]["wakes"]
    assert [row["recorded_wake_id"] for row in wakes] == ["wake-1", "wake-2"]
    assert wakes[0]["status"] == "PASS"
    assert wakes[1]["step"] == "census" and wakes[1]["expectations"] == []
    assert json.loads(
        (sdk_evidence.path / "journey-generated-wake-census"
         / "wake-1-wake-2.json").read_text())["error"]["step"] == "census"
    record = _census_record(sdk_evidence)
    assert record["observed"] == ["wake-1", "wake-2"] and record["reported"] == ["wake-1"]
    sdk_evidence.record("run_finished")


async def test_late_unsettled_wake_at_shutdown_fails_the_census(
        clean_pg_url, tmp_path, monkeypatch, evaluation_config, sdk_evidence):
    """A wake row outstanding at the end of the owned App lifecycle —
    written during `stop`, never closed: the census names it unsettled
    and unaccounted, and the run cannot PASS."""

    async def produce(engine):
        await _claim_rows(engine, wake_id=1)
        _record_window(sdk_evidence, 1)

    async def on_stop(engine) -> None:
        await _claim_rows(engine, wake_id=2, state="claimed")

    calls: list[str] = []
    _patch(monkeypatch, calls=calls, produce=produce, on_stop=on_stop)
    async with _world(clean_pg_url, tmp_path, monkeypatch) as subject:
        outcome = await autonomous_journey(subject, _case(PLAN_ONE),
                                           now_ms=0)
    assert outcome.error is not None
    assert sorted(calls) == sorted(MODELS)
    retained = _report(sdk_evidence, _case(PLAN_ONE))
    assert retained["status"] == "ERROR"
    assert retained["coverage"]["status"] == "ERROR"
    assert retained["run"]["wake_census"] == {
        "observed": ["wake-1", "wake-2"], "declared": 1}
    errors = json.dumps(retained["errors"])
    assert "never closed: ['wake-2']" in errors
    assert "absent from the report: ['wake-2']" in errors
    assert "beyond the 1 declared slots: ['wake-2']" in errors
    record = _census_record(sdk_evidence)
    assert record["observed"] == ["wake-1", "wake-2"] and record["reported"] == ["wake-1"]
    sdk_evidence.record("run_finished")


async def test_foreign_wake_at_shutdown_is_named_not_counted(
        clean_pg_url, tmp_path, monkeypatch, evaluation_config, sdk_evidence):
    """A wake in another unit found at the census: named as foreign
    evidence, never bound to this unit's declared slots — the run cannot
    PASS while the in-scope population itself still reconciles."""

    async def produce(engine):
        await _claim_rows(engine, wake_id=1)
        _record_window(sdk_evidence, 1)

    async def on_stop(engine) -> None:
        await _claim_rows(engine, wake_id=9,
                            unit="foreign-unit")

    calls: list[str] = []
    _patch(monkeypatch, calls=calls, produce=produce, on_stop=on_stop)
    async with _world(clean_pg_url, tmp_path, monkeypatch) as subject:
        outcome = await autonomous_journey(subject, _case(PLAN_ONE),
                                           now_ms=0)
    assert outcome.error is not None
    retained = _report(sdk_evidence, _case(PLAN_ONE))
    assert retained["status"] == "ERROR"
    assert retained["run"]["wake_census"] == {
        "observed": ["wake-1"], "declared": 1}
    assert retained["expected_cases"][0]["wakes"] == ["wake-1"]
    errors = json.dumps(retained["errors"])
    assert "foreign unit" in errors
    record = _census_record(sdk_evidence)
    assert record["observed"] == ["wake-1"] and record["reported"] == ["wake-1"]
    sdk_evidence.record("run_finished")
