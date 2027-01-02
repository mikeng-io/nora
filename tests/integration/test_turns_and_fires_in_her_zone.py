"""The times of a turn and of a fire are in the zone of `[cognition] timezone`, whatever zone the
process runs in: a composed Nora on real Postgres, whose model only keeps what it is shown."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from nora import calls
from nora.app.agent_runner import LiveAgentRunner
from nora.app.composition import build_dependencies
from nora.app.fire import lost_job_occasion
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.models import NormalizedMessage
from nora.domain.ports import EngageDecision, EngagementRequest
from nora.domain.tag_trace import TagTrace
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.testing import FakeRosterSource
from tests.builders import override_config
from tests.fakes import SinkSender
from tests.infra.test_situation_staleness import intention
from tests.integration.live_call_world import PERSON, live_calls
from tests.test_composition import cfg, owned_dependencies  # noqa: F401
from tests.unit.test_fire_path import _compute_job

pytestmark = pytest.mark.integration

#: Yesterday evening in São Paulo, and the afternoon on the Chatham Islands.
NOW = datetime(2026, 7, 20, 2, 5, tzinfo=UTC)
STATED = {
    "America/Sao_Paulo": "Sun 2026-07-19T23:05-03:00 (America/Sao_Paulo)",
    "Pacific/Chatham": "Mon 2026-07-20T14:50+12:45 (Pacific/Chatham)",
}
_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?(?:[+-]\d\d:\d\d|Z)")


@pytest.fixture
def process_in_utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    with monkeypatch.context() as environment:
        environment.setenv("TZ", "UTC")
        time.tzset()
        yield
    time.tzset()


def _told_in(zone: str, prompt: str, *shown: datetime) -> None:
    assert f"<clock>{STATED[zone]}</clock>" in prompt
    times = _TIME.findall(prompt)
    for at in shown:
        assert at.astimezone(ZoneInfo(zone)).isoformat(timespec="minutes") in times
    assert {datetime.fromisoformat(at).utcoffset() for at in times} == {
        NOW.astimezone(ZoneInfo(zone)).utcoffset()}


@pytest.mark.parametrize("zone", STATED)
async def test_a_turn_a_job_and_a_plan_that_is_due_tell_the_time_of_the_setting(
    cfg: Any, monkeypatch: pytest.MonkeyPatch, process_in_utc: None, zone: str,
) -> None:
    shown: list[str] = []
    zones: list[ZoneInfo] = []

    async def keep(_self: Any, *, ctx: Any, pre_fill: Any, tag_message: str, **_: Any) -> Any:
        shown.append("".join(
            part["text"] for turn in pre_fill for part in turn["content"]) + tag_message)
        return "end_turn", "", TagTrace(
            ctx.tag_id, ctx.message.conversation_id, (), (), "silent", 0)

    passes = calls.wire.passes

    def made(*args: Any, **parts: Any) -> Any:
        zones.append(parts["zone"])
        return passes(*args, **parts)

    monkeypatch.setattr(LiveAgentRunner, "invoke", keep)
    monkeypatch.setattr(calls.wire, "passes", made)
    cfg.policy_file.write_text(cfg.policy_file.read_text() + 'unit = "nora"\nproactive = true\n')
    deps = await build_dependencies(override_config(cfg, {
        "cognition.timezone": zone, "compute.enabled": True, "heartbeat.enabled": True,
    }), clock=lambda: NOW)
    sink = SinkSender()
    deps.proactive_poller._proactive._room.rosters["signal"] = FakeRosterSource(
        groups={"g1": (frozenset({"+852111"}),)})
    deps.registry.adapters["signal"] = deps.engagement._adapters["signal"] = sink
    sent = NOW - timedelta(minutes=5)
    line = NormalizedMessage("signal", "g1", "group", "generated-account", None,
                             int(sent.timestamp() * 1000), "Generated question", {})
    row = await deps.record_store.append(message=line, person_id="")

    await deps.engagement.run(EngagementRequest(
        message=line, decision=EngageDecision(engage=True, reason="tag"),
        tag_id=uuid.uuid4().hex, message_row_id=row))
    await deps.fire_path.speak(
        lost_job_occasion(_compute_job(conversation_id="g1", requester_person_id="miles")),
        adapter=sink)
    engine = deps.record_store._engine
    await intention(
        SimpleNamespace(graph=SqlCognitiveGraph(engine)), "due", unit="nora",
        origin_room="signal:g1", delivery_mode="choose_moment", owed_to="miles",
        identities=["miles"], asserted_at=sent,
        trigger={"kind": "time", "at": NOW.isoformat(), "zone": "UTC"})
    async with engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            "nora", "intention_due", "due", NOW, "clock", occurrence=NOW.isoformat()))
    await deps.proactive_poller.poll()

    turn, job, plan = shown
    _told_in(zone, turn, sent)
    _told_in(zone, job, sent)
    assert "<intention_due_now " in plan
    _told_in(zone, plan, NOW)
    assert zones == [ZoneInfo(zone)]


async def test_a_call_opens_with_the_time_of_her_zone(
    clean_pg_url: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, process_in_utc: None,
) -> None:
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    zone = "America/Sao_Paulo"
    async with live_calls(
            clean_pg_url, tmp_path, zone=ZoneInfo(zone), clock=lambda: NOW) as world:
        call, opening = await world.passes.open(PERSON)
        await world.passes.end(call)

    assert f"<clock>{STATED[zone]}</clock>" in opening.instructions
