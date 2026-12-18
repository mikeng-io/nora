"""Cognitive Graph spans and metrics fire from real runtime paths with closed outcomes."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.agent.dreamer import AdaptorBudget, AgentRunResult
from nora.agent.egress import LeakGuard
from nora.app.cognition_agent_runner import CognitionRunResult, DreamerAgentRunner
from nora.app.graph_observe import GraphObserve
from nora.app.proactive_fire import FireAgent, FireRoom, ProactiveFire
from nora.app.proactive_poller import ProactivePoller
from nora.app.review_pass import ReviewPass
from nora.app.wake_poller import WakePoller
from nora.config import CognitionConfig
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.identity import PlatformIdentity
from nora.domain.models import ConversationTarget
from nora.memory import (
    AssembledPass,
    DueIntention,
    PassScope,
    ProactiveClaim,
    ReviewTarget,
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
from nora.obs.tracing import TraceIdentityProcessor, build_sampler, span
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


def _gauge_value(metrics: Metrics, name: str) -> float:
    for line in metrics.render().splitlines():
        if line.startswith(f"{name} "):
            return float(line.split()[1])
    raise AssertionError(f"{name} missing from /metrics render")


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
    def __init__(self, tokens: int | None, exc: BaseException | None = None) -> None:
        self._tokens = tokens
        self._exc = exc

    async def run_agent(self, **kwargs):
        spend = kwargs.get("spend")
        if spend is not None and self._tokens is not None:
            spend.total = self._tokens
        if self._exc is not None:
            raise self._exc
        return AgentRunResult(stop_reason="end_turn", total_tokens=self._tokens)


@pytest.mark.asyncio
async def test_wake_poller_emits_session_traced_root_and_counts_multi_cue_once(traced_spans):
    stimulus = GraphStimulus(
        "home", "new_item", "item-1", _NOW, "messages",
        cues=("addresses_nora", "self_reference"),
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
    assert metrics.get("nora_stimulus_total", kind="new_item") == 1
    assert metrics.get("nora_stimulus_total", kind="new_item", cue="addresses_nora") == 1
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
    assert spans["cognition.agent"]["nora.cognition.tokens"] == 420
    assert metrics.get("nora_cognition_pass_tokens_total", kind="wake") == 420


@pytest.mark.asyncio
async def test_cognition_agent_runner_omits_unknown_tokens_from_span_and_registry(traced_spans):
    metrics = Metrics()
    runner = DreamerAgentRunner(
        runtime=_FakeDreamerRuntime(tokens=None), metrics=metrics, agent_name="review",
    )
    await runner.run(
        system_prompt="sys", prompt="hi", tools=[],
        budget=AdaptorBudget(turns=2, total_tokens=1000, output_tokens=200, timeout_seconds=10),
        trace_attributes={"review.unit": "home", "review.pass_id": "review:1"},
    )
    spans = {s.name: dict(s.attributes or {}) for s in traced_spans.get_finished_spans()}
    assert "nora.cognition.tokens" not in spans["cognition.agent"]
    assert spans["cognition.agent"]["nora.cognition.usage_known"] is False
    assert all(name != "nora_cognition_pass_tokens_total" for name, _ in metrics.snapshot())


@pytest.mark.asyncio
async def test_cognition_agent_runner_preserves_partial_tokens_on_timeout(traced_spans):
    metrics = Metrics()
    runner = DreamerAgentRunner(
        runtime=_FakeDreamerRuntime(tokens=310, exc=TimeoutError()),
        metrics=metrics, agent_name="wake",
    )
    with pytest.raises(TimeoutError):
        await runner.run(
            system_prompt="sys", prompt="hi", tools=[],
            budget=AdaptorBudget(turns=2, total_tokens=1000, output_tokens=200, timeout_seconds=10),
            trace_attributes={"wake.unit": "home", "wake.pass_id": "wake:1"},
        )
    spans = {s.name: dict(s.attributes or {}) for s in traced_spans.get_finished_spans()}
    assert spans["cognition.agent"]["nora.outcome"] == "TimeoutError"
    assert spans["cognition.agent"]["nora.cognition.tokens"] == 310
    assert metrics.get("nora_cognition_pass_tokens_total", kind="wake") == 310


@pytest.mark.asyncio
async def test_cognition_agent_runner_preserves_partial_tokens_on_wake_deadline_cancel(
    traced_spans,
):
    from nora.app.wake_pass import WakePassRunner
    from nora.memory import AssembledPass, PassScope, ReadingRoom, WakeFailed

    class _CancellingRuntime:
        async def run_agent(self, **kwargs):
            spend = kwargs.get("spend")
            try:
                await asyncio.sleep(10)
            finally:
                if spend is not None:
                    spend.total = 310

    class _Rooms:
        async def scope(self, _claim):
            return PassScope(ReadingRoom("signal", "dm-1"), "home", nora_name="Nora"), True

        async def floor(self, _claim, _scope, _now):
            return (), frozenset()

    stimulus = GraphStimulus("home", "strong_cue", "item-1", _NOW, "messages")

    async def _assemble_wake(*_a):
        return AssembledPass(
            blocks=(), shown=frozenset(), observed=frozenset(),
            agenda_stimuli=(stimulus.graph_id,), status="ok", cause=None,
        )

    class _Surface:
        def bind(self, *_a):
            return ()

    class _Instructions:
        def for_objective(self, *_a, **_k):
            return SimpleNamespace(text="sys", sha256="sha")

    metrics = Metrics()
    agent = DreamerAgentRunner(
        runtime=_CancellingRuntime(), metrics=metrics, agent_name="wake",  # type: ignore[arg-type]
    )
    wake_runner = WakePassRunner(
        rooms=_Rooms(), assembler=SimpleNamespace(assemble=_assemble_wake), surface=_Surface(),  # type: ignore[arg-type]
        agent=agent, instructions=_Instructions(),  # type: ignore[arg-type]
        budget=AdaptorBudget(turns=2, total_tokens=1000, output_tokens=200, timeout_seconds=0.02),
        model="m", revisions=dict, clock=lambda: _NOW,
    )
    claim = WakeClaim(WakeGroup("home", None), (stimulus,), _NOW, "strong_cue")

    outcome = await wake_runner.run(claim)
    assert outcome == WakeFailed("bound")
    spans = {s.name: dict(s.attributes or {}) for s in traced_spans.get_finished_spans()}
    assert spans["cognition.agent"]["nora.outcome"] == "CancelledError"
    assert spans["cognition.agent"]["nora.cognition.tokens"] == 310
    assert spans["cognition.agent"]["nora.cognition.usage_known"] is True
    assert metrics.get("nora_cognition_pass_tokens_total", kind="wake") == 310


@pytest.mark.asyncio
async def test_graph_observe_records_stage_outcomes_and_scrape_tick_age():
    now = [100.0]

    class _Ok:
        async def run_once(self, *, unit=None):
            return None

    class _Boom:
        async def run_once(self, *, unit=None):
            raise RuntimeError("boom")

    metrics = Metrics()
    observe = GraphObserve(
        clock=_Ok(), matcher=_Boom(), verifier=_Ok(), watches=None,
        metrics=metrics, mono=lambda: now[0],
    )
    first_started = asyncio.Event()
    release_first = asyncio.Event()

    async def _gated_tick(unit=None):
        first_started.set()
        await release_first.wait()
        await GraphObserve.tick(observe, unit=unit)

    observe.tick = _gated_tick  # type: ignore[method-assign]
    task = asyncio.create_task(observe.run())
    await first_started.wait()
    now[0] = 220.0  # 120s elapsed: still within default 120s startup grace -> 0.0
    assert _gauge_value(metrics, "nora_graph_observe_last_tick_age_seconds") == 0.0
    now[0] = 550.0  # 450s elapsed (330s past grace): first-tick stall IS visible (> 300s)
    assert _gauge_value(metrics, "nora_graph_observe_last_tick_age_seconds") == 330.0

    release_first.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert metrics.get("nora_graph_observe_ticks_total", stage="graph_clock", outcome="ok") == 1
    assert metrics.get(
        "nora_graph_observe_ticks_total", stage="condition_matcher", outcome="error",
    ) == 1
    assert metrics.get("nora_errors_total", stage="condition_matcher") == 1
    assert _gauge_value(metrics, "nora_graph_observe_last_tick_age_seconds") == 0.0
    now[0] = 900.0
    assert _gauge_value(metrics, "nora_graph_observe_last_tick_age_seconds") == 350.0


@pytest.mark.asyncio
async def test_proactive_poller_scrape_gauge_tracks_batch_progress_and_stall():
    now = [10.0]
    due = tuple(
        DueIntention("home", f"int-{i}", None, "p1", _NOW, None, f"occ-{i}")
        for i in range(5)
    )

    class _Claims:
        async def recover(self, _now, _bound):
            return None

        async def due_intentions(self, _now):
            return due

        async def claim(self, d, _now):
            return ProactiveClaim(d, _NOW)

        async def settle(self, _claim, _now):
            return "closed"

    class _Landing:
        async def resolve(self, _due):
            return None

    seen_ages: list[float] = []

    class _Proactive:
        async def run(self, _claim, _target):
            now[0] += 100.0
            seen_ages.append(_gauge_value(metrics, "nora_proactive_last_tick_age_seconds"))

    metrics = Metrics()
    poller = ProactivePoller(
        _Claims(), None, _Landing(), _Proactive(), lambda: _NOW,  # type: ignore[arg-type]
        tick_seconds=999.0, timeout_seconds=30.0, metrics=metrics, mono=lambda: now[0],
    )
    task = asyncio.create_task(poller.run())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(seen_ages) == 5
    assert max(seen_ages) <= 100.0
    assert _gauge_value(metrics, "nora_proactive_last_tick_age_seconds") == 0.0
    now[0] += 360.0
    assert _gauge_value(metrics, "nora_proactive_last_tick_age_seconds") == 360.0


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["ok", "unavailable"])
async def test_review_assembly_runs_under_review_root_span(traced_spans, status):
    class _Targets:
        async def due_review_targets(self, _unit, _now):
            return (ReviewTarget("lesson-1", "lesson", None, _NOW),)

    class _Rooms:
        async def room_keys(self, _unit):
            return {}, frozenset()

        async def scope_for(self, _unit, _room):
            return PassScope(ReadingRoom("signal", "g1", whole_unit=True), "home"), False

    async def _assemble_review(*_args):
        with span("cognition.assemble", **{"nora.pass_name": "review"}):
            if status == "unavailable":
                return AssembledPass((), "unavailable", "db_down", frozenset(), True)
            return AssembledPass(
                (), "ok", None, frozenset({"lesson-1"}), True,
                review_due=(("lesson-1", _NOW),), review_next=_NOW,
            )

    class _Surface:
        def bind(self, *_a, **_k):
            return []

    class _Admission:
        async def admit(self, *_a, **_k):
            return SimpleNamespace(outcomes=())

    class _Agent:
        async def run(self, **_k):
            with span("cognition.agent"):
                return CognitionRunResult(stop_reason="end_turn", total_tokens=50)

    class _Instructions:
        def for_objective(self, _name):
            return SimpleNamespace(text="review", sha256="sha")

    metrics = Metrics()
    review = ReviewPass(
        targets=_Targets(), rooms=_Rooms(), assembler=SimpleNamespace(assemble=_assemble_review),
        surface=_Surface(),
        admission=_Admission(), agent=_Agent(), instructions=_Instructions(),
        budget=AdaptorBudget(turns=2, total_tokens=100, output_tokens=50, timeout_seconds=10),
        model="m", revisions=dict, policy=Policy(()), clock=lambda: _NOW, metrics=metrics,
    )
    await review._review_scope(
        "home", None, _NOW, [ReviewTarget("lesson-1", "lesson", None, _NOW)], frozenset(),
    )

    finished = {s.name: s for s in traced_spans.get_finished_spans()}
    root = finished["review"]
    assemble_span = finished["cognition.assemble"]
    assert assemble_span.context.trace_id == root.context.trace_id
    assert assemble_span.parent is not None
    assert assemble_span.parent.span_id == root.context.span_id
    if status == "unavailable":
        assert dict(root.attributes or {})["nora.outcome"] == "unavailable"
        assert metrics.get("nora_cognition_review_total", outcome="unavailable") == 1
    else:
        agent_span = finished["cognition.agent"]
        assert agent_span.context.trace_id == root.context.trace_id
        assert agent_span.parent.span_id == root.context.span_id
        assert metrics.get("nora_cognition_review_total", outcome="failed") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("delivered", "recheck_status", "ok", "reason", "spoke", "silent"), [
    (True, "deliver", True, "end_turn", 1, 0),
    (False, "deliver", True, "end_turn", 0, 1),
    (False, "withhold", True, "end_turn", 0, 0),
    (False, "unavailable", True, "end_turn", 0, 0),
    (False, "deliver", True, "limit_turns", 0, 0),
    (False, "deliver", False, "end_turn", 0, 0),
])
async def test_proactive_fire_counts_spoke_and_deliberate_silence_only(
    monkeypatch, delivered, recheck_status, ok, reason, spoke, silent,
):
    from nora.app import proactive_fire as mod

    metrics = Metrics()
    deliverer = SimpleNamespace(
        delivered=delivered, attempted=delivered, called=delivered,
        last_outcome="sent" if delivered else "",
    )
    fake_handle = SimpleNamespace(
        deliverer=deliverer, guard=None, tool_call_log=None,
        reasoning_watch=None, hooks=(), links=None,
    )
    captured: dict[str, object] = {}

    def fake_build(**kwargs):
        captured["send_permitted"] = kwargs["send_permitted"]
        return fake_handle

    monkeypatch.setattr(mod.deliver, "build", fake_build)

    async def fake_invoke(**_k):
        if recheck_status != "deliver":
            send_permitted = captured["send_permitted"]
            assert callable(send_permitted)
            assert await send_permitted() is False
        return ok, None, reason, 0.1, SimpleNamespace(outcome="ok" if ok else "error")

    monkeypatch.setattr(mod.invoke, "run", fake_invoke)
    monkeypatch.setattr(mod, "record_pass_failure", lambda **_k: asyncio.sleep(0))

    class _Recheck:
        async def recheck(self, *_a, **_k):
            return SimpleNamespace(
                status=recheck_status,
                reason="busy" if recheck_status != "deliver" else None,
            )

    class _Acts:
        async def record_silence(self, *_a, **_k):
            return None

        async def record_failure(self, *_a, **_k):
            return None

    class _Claims:
        async def settle(self, *_a, **_k):
            return "closed"

    async def _assemble_proactive(*_a, **_k):
        return SimpleNamespace(intention_visible=True, shown=frozenset(), render=lambda: "p")

    class _Registry:
        content_checks = False

        def budgets(self):
            return {"message_send": 1}

        def terminal_tools(self):
            return frozenset()

        def tool_param_names(self):
            return {}

        def cacheable_tools(self):
            return frozenset()

        def surface(self, **_k):
            return SimpleNamespace(
                tools=(), hooks=(), prompt_catalogue="", limits=lambda lim: lim,
            )

    class _Adapter:
        platform = "signal"

        async def resolve_identity(self):
            return PlatformIdentity("signal", "nora")

    class _Access:
        def persons_view(self):
            return Persons({}, {})

        async def room_refs(self, *_a):
            return ()

        async def direct_holder(self, *_a):
            return "p1"

    records = SimpleNamespace(delivery_acts=object())
    room = FireRoom(
        _Access(), records, Persons({}, {}), None, None, Policy(()),
        {"signal": _Adapter()}, {}, None, None,  # type: ignore[arg-type]
    )
    agent = FireAgent(
        SimpleNamespace(model_id="m"), _Registry(),
        SimpleNamespace(get=lambda **_k: SimpleNamespace(sha256="s")),
        "", "Nora", 10, None, False, 5.0, metrics, dict, None, None,  # type: ignore[arg-type]
    )
    fire = ProactiveFire(
        room, agent, SimpleNamespace(assemble=_assemble_proactive), _Claims(), _Acts(), _Recheck(),
        lambda: _NOW,
    )
    claim = ProactiveClaim(
        DueIntention("home", "int-1", None, "p1", _NOW, None, "occ-1"), _NOW,
    )
    from nora.domain.models import NormalizedMessage, TagContext

    message = NormalizedMessage("signal", "dm-1", "dm", "", None, 0, "", {}, admitted_unit="home")
    ctx = TagContext("proactive:1", message, None, (), 0.0, room_members=(), presence=None)
    monkeypatch.setattr(fire, "_context", lambda *_a, **_k: asyncio.sleep(0, result=ctx))

    await fire.run(claim, ConversationTarget("signal", "dm-1", "dm"))
    assert metrics.get("nora_proactive_spoke_total", platform="signal") == spoke
    assert metrics.get("nora_proactive_silence_total", platform="signal") == silent


@pytest.mark.asyncio
async def test_proactive_fire_does_not_count_guard_refusal_as_deliberate_silence(monkeypatch):
    from nora.app import proactive_fire as mod
    from nora.domain.models import NormalizedMessage, TagContext

    metrics = Metrics()
    captured: dict[str, object] = {}
    real_build = mod.deliver.build

    def spy_build(**kwargs):
        handle = real_build(**kwargs)
        captured["deliverer"] = handle.deliverer
        return handle

    monkeypatch.setattr(mod.deliver, "build", spy_build)

    async def fake_invoke(**_k):
        deliverer = captured["deliverer"]
        assert await deliverer.deliver("reply leaking CANARY-SECRET-TOKEN") is False  # type: ignore[attr-defined]
        return True, None, "end_turn", 0.1, SimpleNamespace(outcome="ok")

    monkeypatch.setattr(mod.invoke, "run", fake_invoke)
    monkeypatch.setattr(mod, "record_pass_failure", lambda **_k: asyncio.sleep(0))

    class _Recheck:
        async def recheck(self, *_a, **_k):
            return SimpleNamespace(status="deliver", reason=None)

    class _Acts:
        def __init__(self):
            self.silences: list[str | None] = []

        async def record_silence(self, _auth, *, reason=None, **_k):
            self.silences.append(reason)

        async def record_failure(self, *_a, **_k):
            return None

    class _Claims:
        async def settle(self, *_a, **_k):
            return "closed"

    async def _assemble_proactive(*_a, **_k):
        return SimpleNamespace(intention_visible=True, shown=frozenset(), render=lambda: "p")

    class _Registry:
        content_checks = False

        def budgets(self):
            return {"message_send": 1}

        def terminal_tools(self):
            return frozenset()

        def tool_param_names(self):
            return {}

        def cacheable_tools(self):
            return frozenset()

        def surface(self, **_k):
            return SimpleNamespace(
                tools=(), hooks=(), prompt_catalogue="", limits=lambda lim: lim,
            )

    class _Adapter:
        platform = "signal"

        async def resolve_identity(self):
            return PlatformIdentity("signal", "nora")

    class _Access:
        def persons_view(self):
            return Persons({}, {})

        async def room_refs(self, *_a):
            return ()

        async def direct_holder(self, *_a):
            return "p1"

    acts = _Acts()
    records = SimpleNamespace(delivery_acts=object())
    room = FireRoom(
        _Access(), records, Persons({}, {}), None, None, Policy(()),
        {"signal": _Adapter()}, {}, None, None,  # type: ignore[arg-type]
    )
    doctrine = SimpleNamespace(sha256="s", doctrine_text="doctrine", sections=())
    agent = FireAgent(
        SimpleNamespace(model_id="m"), _Registry(),
        SimpleNamespace(get=lambda **_k: doctrine),
        "CANARY-SECRET-TOKEN", "Nora", 10, None, False, 5.0, metrics, dict, None, None,  # type: ignore[arg-type]
    )
    fire = ProactiveFire(
        room, agent, SimpleNamespace(assemble=_assemble_proactive), _Claims(), acts, _Recheck(),
        lambda: _NOW,
    )
    claim = ProactiveClaim(
        DueIntention("home", "int-1", None, "p1", _NOW, None, "occ-1"), _NOW,
    )
    message = NormalizedMessage("signal", "dm-1", "dm", "", None, 0, "", {}, admitted_unit="home")
    ctx = TagContext("proactive:1", message, None, (), 0.0, room_members=(), presence=None)
    monkeypatch.setattr(fire, "_context", lambda *_a, **_k: asyncio.sleep(0, result=ctx))

    await fire.run(claim, ConversationTarget("signal", "dm-1", "dm"))
    deliverer = captured["deliverer"]
    assert deliverer.called is True  # type: ignore[attr-defined]
    assert deliverer.attempted is False  # type: ignore[attr-defined]
    assert deliverer.last_outcome == "doctrine_leak"  # type: ignore[attr-defined]
    assert acts.silences == ["doctrine_leak"]
    assert metrics.get("nora_proactive_spoke_total", platform="signal") == 0
    assert metrics.get("nora_proactive_silence_total", platform="signal") == 0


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
async def test_proactive_and_wake_pollers_surface_first_tick_stall_after_startup_grace():
    now = [100.0]
    p_started, p_release = asyncio.Event(), asyncio.Event()
    w_started, w_release = asyncio.Event(), asyncio.Event()

    class _BlockedClaims:
        async def recover(self, _now, _bound):
            p_started.set()
            await p_release.wait()

        async def due_intentions(self, _now):
            return ()

    class _BlockedWakeStore:
        async def recover(self, *_a, **_k):
            w_started.set()
            await w_release.wait()

        async def groups(self, _now):
            return (), 0

    metrics = Metrics()
    proactive = ProactivePoller(
        _BlockedClaims(), None, None, None, lambda: _NOW,  # type: ignore[arg-type]
        tick_seconds=30.0, timeout_seconds=30.0, metrics=metrics, mono=lambda: now[0],
    )
    wake = WakePoller(
        _BlockedWakeStore(), _FakeWakeRunner(WakeClosed()),  # type: ignore[arg-type]
        metrics, lambda: _NOW, config=CognitionConfig(tick_seconds=30), mono=lambda: now[0],
    )
    # Disabled loops (run() never started) report 0.0 regardless of clock.
    now[0] = 9999.0
    assert proactive._poll_age() == 0.0
    assert wake._poll_age() == 0.0

    now[0] = 100.0
    p_task = asyncio.create_task(proactive.run())
    w_task = asyncio.create_task(wake.run())
    await p_started.wait()
    await w_started.wait()

    # Within default 120s startup grace: 0.0 (no startup false page).
    now[0] = 220.0
    assert _gauge_value(metrics, "nora_proactive_last_tick_age_seconds") == 0.0
    assert _gauge_value(metrics, "nora_wake_last_poll_age_seconds") == 0.0

    # Past grace with first tick still hung: elapsed - grace rises above 300s threshold.
    now[0] = 550.0
    assert _gauge_value(metrics, "nora_proactive_last_tick_age_seconds") == 330.0
    assert _gauge_value(metrics, "nora_wake_last_poll_age_seconds") == 330.0

    # Completing the first poll immediately resets age to 0.0.
    p_release.set()
    w_release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert _gauge_value(metrics, "nora_proactive_last_tick_age_seconds") == 0.0
    assert _gauge_value(metrics, "nora_wake_last_poll_age_seconds") == 0.0

    for t in (p_task, w_task):
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t


def test_bounded_unavailable_counters_are_seeded_at_zero_and_match_domain_enums():
    from typing import get_args

    from nora.memory.app.admission import _PROPOSAL_KINDS
    from nora.memory.domain.pass_declarations import PassName
    from nora.obs.metric_specs import _ADMISSION_KINDS, _PASS_NAMES, _SEEDED_UNAVAILABLE_SERIES

    assert set(_PASS_NAMES) == set(get_args(PassName))
    assert set(_ADMISSION_KINDS) == set(_PROPOSAL_KINDS.values())

    metrics = Metrics()
    rendered = metrics.render()
    for name, labels in _SEEDED_UNAVAILABLE_SERIES:
        label_str = ",".join(f'{k}="{v}"' for k, v in sorted(labels.items()))
        assert f"{name}{{{label_str}}} 0.0" in rendered

    metrics.inc("nora_cognition_review_total", outcome="unavailable")
    assert 'nora_cognition_review_total{outcome="unavailable"} 1.0' in metrics.render()
