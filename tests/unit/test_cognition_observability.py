"""Cognitive Graph spans and metrics fire from real runtime paths with closed outcomes."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.agent.dreamer import AdaptorBudget, AgentRunResult
from nora.agent.egress import LeakGuard
from nora.app.cognition_agent_runner import DreamerAgentRunner
from nora.app.graph_observe import GraphObserve
from nora.app.proactive_poller import ProactivePoller
from nora.app.wake_poller import WakePoller
from nora.config import CognitionConfig
from nora.domain.graph_stimuli import GraphStimulus
from nora.memory import (
    WakeClaim,
    WakeClosed,
    WakeFailed,
    WakeGroup,
)
from nora.memory.app.admission import AdmissionService
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.admission_proposals import CreateClaim, PassContext, Scope
from nora.memory.domain.retrieval import (
    Candidates,
    ReadingRoom,
    RetrievalAnchors,
    RetrievalBounds,
    RetrievalUnavailableError,
)
from nora.obs import tracing as _tracing
from nora.obs.metrics import Metrics
from nora.obs.tracing import TraceIdentityProcessor, build_sampler
from nora.persons import Persons
from nora.policy import Policy

_NOW = datetime(2026, 12, 18, 0, 0, tzinfo=UTC)


@pytest.fixture
def traced_spans(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider(sampler=build_sampler())
    provider.add_span_processor(TraceIdentityProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(_tracing.trace, "get_tracer", provider.get_tracer)
    yield exporter
    provider.shutdown()


class _FakeWakeStore:
    def __init__(self, claim: WakeClaim | None) -> None:
        self._claim = claim
        self.settled: list[object] = []

    async def groups(self, now):
        return (WakeGroup("home", None),), 0

    async def recover(self, now, bound, running=frozenset(), unit=None):
        return None

    async def claim(self, group, now, policy):
        claim, self._claim = self._claim, None
        return claim

    async def settle(self, claim, outcome, now):
        self.settled.append(outcome)
        return 0


class _FakeWakeRunner:
    def __init__(self, outcome) -> None:
        self._outcome = outcome

    async def run(self, claim):
        return self._outcome


class _FakeDreamerRuntime:
    def __init__(self, tokens: int | None) -> None:
        self._tokens = tokens

    async def run_agent(self, **_kwargs):
        return AgentRunResult(stop_reason="end_turn", total_tokens=self._tokens)


@pytest.mark.asyncio
async def test_wake_poller_emits_session_traced_root_and_metrics(traced_spans):
    stimulus = GraphStimulus(
        "home", "new_item", "item-1", _NOW, "messages", cues=("commitment",),
    )
    claim = WakeClaim(WakeGroup("home", None), (stimulus,), _NOW, "settled")
    metrics = Metrics()
    poller = WakePoller(
        _FakeWakeStore(claim), _FakeWakeRunner(WakeClosed()),
        metrics, lambda: _NOW, config=CognitionConfig(),
    )

    await poller.poll()
    await poller.drain()

    spans = {s.name: dict(s.attributes or {}) for s in traced_spans.get_finished_spans()}
    wake = spans["wake"]
    assert wake["nora.loop"] == "reflection"
    assert wake["nora.pass_kind"] == "wake"
    assert wake["nora.unit"] == "home"
    assert wake["nora.wake.reason"] == "settled"
    assert wake["nora.outcome"] == "closed"
    assert wake["session.id"] == claim.pass_id
    assert wake["gen_ai.conversation.id"] == claim.pass_id

    assert metrics.get("nora_cognition_wake_total", reason="settled", mode="live") == 1
    assert metrics.get("nora_cognition_wake_outcomes_total", outcome="closed") == 1
    assert metrics.get("nora_stimulus_total", kind="new_item", cue="commitment") == 1
    assert len(metrics.observations("nora_cognition_wake_seconds")) == 1


@pytest.mark.asyncio
async def test_wake_poller_records_failure_cause_in_outcome_metric(traced_spans):
    stimulus = GraphStimulus("home", "strong_cue", "item-2", _NOW, "messages")
    claim = WakeClaim(WakeGroup("home", None), (stimulus,), _NOW, "strong_cue")
    metrics = Metrics()
    poller = WakePoller(
        _FakeWakeStore(claim), _FakeWakeRunner(WakeFailed("room_busy")),
        metrics, lambda: _NOW, config=CognitionConfig(),
    )

    await poller.poll()
    await poller.drain()

    assert metrics.get("nora_cognition_wake_outcomes_total", outcome="room_busy") == 1
    assert metrics.get("nora_stimulus_total", kind="strong_cue", cue="none") == 1


@pytest.mark.asyncio
async def test_cognition_agent_runner_uses_cognition_span_and_counts_known_tokens(traced_spans):
    metrics = Metrics()
    runner = DreamerAgentRunner(
        runtime=_FakeDreamerRuntime(tokens=420), metrics=metrics, agent_name="wake",
    )
    await runner.run(
        system_prompt="sys", prompt="hi", tools=[],
        budget=AdaptorBudget(turns=2, total_tokens=1000, output_tokens=200, timeout_seconds=10),
        trace_attributes={"wake.unit": "home", "wake.pass_id": "wake:1"},
    )
    spans = {s.name: dict(s.attributes or {}) for s in traced_spans.get_finished_spans()}
    assert "cognition.agent" in spans
    assert "dream:cognition" not in spans
    assert "nora.dreamer.adaptor" not in spans["cognition.agent"]
    assert spans["cognition.agent"]["nora.pass_kind"] == "wake"
    assert metrics.get("nora_cognition_pass_tokens_total", kind="wake") == 420


@pytest.mark.asyncio
async def test_cognition_agent_runner_omits_token_count_when_usage_unknown(traced_spans):
    metrics = Metrics()
    runner = DreamerAgentRunner(
        runtime=_FakeDreamerRuntime(tokens=None), metrics=metrics, agent_name="review",
    )
    await runner.run(
        system_prompt="sys", prompt="hi", tools=[],
        budget=AdaptorBudget(turns=2, total_tokens=1000, output_tokens=200, timeout_seconds=10),
        trace_attributes={"review.unit": "home", "review.pass_id": "review:1"},
    )
    assert metrics.get("nora_cognition_pass_tokens_total", kind="review") == 0


@pytest.mark.asyncio
async def test_graph_observe_records_stage_outcomes_separately():
    class _Ok:
        async def run_once(self, *, unit=None):
            return None

    class _Boom:
        async def run_once(self, *, unit=None):
            raise RuntimeError("boom")

    metrics = Metrics()
    observe = GraphObserve(
        clock=_Ok(), matcher=_Boom(), verifier=_Ok(), watches=None, metrics=metrics,
    )
    await observe.tick()

    assert metrics.get("nora_graph_observe_ticks_total", stage="graph_clock", outcome="ok") == 1
    assert metrics.get(
        "nora_graph_observe_ticks_total", stage="condition_matcher", outcome="error",
    ) == 1
    assert metrics.get("nora_errors_total", stage="condition_matcher") == 1
    assert metrics.get(
        "nora_graph_observe_ticks_total", stage="intention_verify", outcome="ok",
    ) == 1
    assert metrics.get("nora_graph_observe_ticks_total", stage="watch_poller") == 0


def test_retired_pre_cg_metrics_are_absent_from_registry():
    text = Metrics().render()
    for retired in (
        "nora_heartbeat_last_tick_age_seconds",
        "nora_dream_screened_total",
        "nora_standing_overflow_refusals_total",
        "nora_message_reading_calls_total",
        "nora_note_index_entries",
    ):
        assert f"TYPE {retired} " not in text
    for live in (
        "nora_cognition_wake_outcomes_total",
        "nora_cognition_wake_brakes_total",
        "nora_cognition_pass_tokens_total",
        "nora_cognition_review_total",
        "nora_cognition_admission_total",
        "nora_cognition_assembly_total",
        "nora_cognition_query_total",
        "nora_graph_observe_ticks_total",
        "nora_graph_observe_last_tick_age_seconds",
        "nora_proactive_last_tick_age_seconds",
        "nora_wake_last_poll_age_seconds",
    ):
        assert f"TYPE {live} " in text


@pytest.mark.asyncio
async def test_admission_emits_span_and_refusal_metrics(traced_spans):
    class _NoopStore:
        async def confirmed(self, *_args):
            return False

    class _NoSlots:
        def is_held(self, _unit: str, _room: str | None) -> bool:
            return False

    metrics = Metrics()
    service = AdmissionService(
        _NoopStore(), AdmissionIdentity(Persons({}, {}), Policy(()), content_checks=False),
        LeakGuard(
            SimpleNamespace(doctrine_text="doctrine", sections=()), "",  # type: ignore[arg-type]
        ),
        content_checks=False, room_slots=_NoSlots(), metrics=metrics,
    )
    ctx = PassContext(
        "missing-unit", None, False, "wake", "reflection", "wake:1", "trace:1",
        "model", "c", "i", "s", "cfg", "id", "pol",
    )
    proposal = CreateClaim(
        id="claim-1", basis="inferred", scope=Scope("unit", "missing-unit"),
        content="likes tea",
    )
    result = await service.admit((proposal,), ctx, ())

    assert len(result.outcomes) == 1
    spans = {s.name: dict(s.attributes or {}) for s in traced_spans.get_finished_spans()}
    assert spans["cognition.admit"]["nora.occasion"] == "wake"
    assert spans["cognition.admit"]["nora.cognition.refused"] == 1
    assert metrics.get(
        "nora_cognition_admission_total", kind="create_claim", outcome="refused",
    ) == 1
    assert metrics.get("nora_cognition_refused_total", verb="create_claim", rule="wrong_unit") == 1


@pytest.mark.asyncio
async def test_retrieval_emits_cognition_query_span_and_status_metrics(traced_spans):
    class _EmptyGraph:
        async def seed_anchors(self, *_a, **_k):
            return Candidates()

        async def search_lexical(self, *_a, **_k):
            return Candidates()

        async def search_dense(self, *_a, **_k):
            return Candidates()

        async def recent_settled(self):
            return Candidates()

    class _Reader:
        def __init__(self, fail: bool) -> None:
            self._fail = fail

        @asynccontextmanager
        async def open_retrieval(self, *_a, **_k):
            if self._fail:
                raise RetrievalUnavailableError("db_down")
            yield _EmptyGraph()

    bounds = RetrievalBounds(depth=1, fan_out=5, rows=10, since=_NOW, until=_NOW)
    room = ReadingRoom("signal", "g1")
    metrics = Metrics()
    ok_res = await RetrievalService(_Reader(False), None, metrics=metrics).retrieve(
        room, RetrievalAnchors(), bounds, now=_NOW,
    )
    err_res = await RetrievalService(_Reader(True), None, metrics=metrics).retrieve(
        room, RetrievalAnchors(), bounds, now=_NOW,
    )

    assert ok_res.status == "nothing_found"
    assert err_res.status == "unavailable"
    spans = [s for s in traced_spans.get_finished_spans() if s.name == "cognition.query"]
    assert [dict(s.attributes or {})["nora.outcome"] for s in spans] == [
        "nothing_found", "unavailable",
    ]
    assert metrics.get("nora_cognition_query_total", status="nothing_found") == 1
    assert metrics.get("nora_cognition_query_total", status="unavailable") == 1
    assert len(metrics.observations("nora_cognition_query_seconds")) == 2


@pytest.mark.asyncio
async def test_proactive_poller_updates_tick_age_gauge():
    class _EmptyClaims:
        async def recover(self, _now, _bound):
            return None

        async def due_intentions(self, _now):
            return ()

        async def claim(self, _due, _now):
            return None

        async def settle(self, _claim, _now):
            return None

    metrics = Metrics()
    poller = ProactivePoller(
        _EmptyClaims(), None, None, None, lambda: _NOW,  # type: ignore[arg-type]
        tick_seconds=1.0, timeout_seconds=5.0, metrics=metrics,
    )
    await poller.poll()
    assert poller._last_poll is not None
