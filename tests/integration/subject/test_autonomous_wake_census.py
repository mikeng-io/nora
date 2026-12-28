"""Closed-lifecycle wake census controls for the autonomous journey.

Each drives the REAL `autonomous_journey` entry over REAL wake rows written at an arranged
instant: deterministic timing, never a model decision. A wake after the last planned wait and
before the owned shutdown completes invalidates the run. `prepare_effect_reads` runs DDL: a
database per case."""

from __future__ import annotations

import contextlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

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
from tests.integration.subject.test_sdk_recorded_caller import (
    sdk_evidence as sdk_evidence,
)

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
                               "ambient": None}}
        work = [{"id": 1, "kind": "ingest", "state": "done"}]
        return incoming, event, work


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


def _report(sdk_evidence: Any, case: Any) -> dict[str, Any]:
    return json.loads((sdk_evidence.path / f"journey-{case.name}"
                       / "report.json").read_text())


def _census_record(sdk_evidence: Any) -> dict[str, Any]:
    records = [event for event in read_events(sdk_evidence.path)
               if event.get("kind") == "journey_wake_census"]
    assert records, "the census never recorded its population"
    return records[-1]


async def test_claim_wait_timeout_names_the_units_passes_and_unclaimed_stimuli(
        clean_pg_url, tmp_path, monkeypatch):
    """A timed-out claim wait names slow, never claimed or never closed, with the unit's passes
    and unclaimed stimuli but no message body; another unit's pass is not counted."""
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


