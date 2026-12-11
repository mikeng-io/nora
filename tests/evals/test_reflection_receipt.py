"""A wake's receipt reads its rounds, cost, served model, operations and leaks from the run's seams.

The scripted wake dispatches through the real bounded client over a mock transport, so the
counts come from the same budget and served-identity seams a paid wake would use."""

import json
from datetime import UTC, datetime

import httpx
import openai
import pytest

from evals.reflection_replay import ObservedWake, ReflectionReceipt
from nora.agent import factory
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.run_budget import RunBudget, RunBudgetError, active_run_budget
from nora.memory.domain.clock_projection import clock_projection
from nora.memory.domain.wake import WakeClaim, WakeClosed, WakeGroup
from nora.obs.metrics import Metrics

CLOCK = datetime(2026, 10, 2, 0, 0, tzinfo=UTC)
SERVED = "generated-model-served"


def _claim() -> WakeClaim:
    stimulus = GraphStimulus("generated-unit", "new_item", "item-1", CLOCK, "messages")
    return WakeClaim(WakeGroup("generated-unit", None), "signal:room", (stimulus,), CLOCK, "batch")


def _request_event(order: int, text: str) -> dict:
    body = {"model": "m", "messages": [{"role": "user", "content": text}]}
    return {"name": "nora.model.request", "kind": "span_finished", "run_id": "run",
            "case_id": None, "time_ns": order * 1000, "order": order,
            "attributes": {"nora.model.request.body": json.dumps(body)}}


class Evidence:
    """The run's evidence window over a list the wake appends to."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def cursor(self) -> tuple[int, int]:
        return len(self.events), 0

    def since(self, cursor: tuple[int, int]) -> list[dict]:
        return self.events[cursor[0]:]


class ScriptedWake:
    """One HTTP attempt per scripted answer: a usage pair is a round, `None` a dropped attempt."""

    def __init__(self, script, *, evidence=None, texts=(), metrics=None, calls=(), projected=()):
        self.script = list(script)
        self.evidence, self.texts, self.projected = evidence, texts, projected
        self.metrics, self.calls = metrics, calls

    async def run(self, claimed: WakeClaim) -> WakeClosed:
        async def answer(_request: httpx.Request) -> httpx.Response:
            usage = self.script.pop(0)
            if usage is None:
                raise httpx.ConnectError("generated drop")  # the budget charges it as spent
            return httpx.Response(200, headers={"x-omniroute-model": SERVED}, json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]}})

        client = factory.create_client(
            base_url="https://generated.invalid/v1", api_key="generated-key",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)))
        async with client:
            while self.script:
                try:
                    await client.chat.completions.create(
                        model="m", max_tokens=200, messages=[{"role": "user", "content": "hi"}])
                except openai.APIConnectionError:
                    continue  # the retry the agent's own policy would make
        for order, text in enumerate(self.texts, start=1):
            self.evidence.events.append(_request_event(order, text))
        for status in self.calls:
            self.metrics.inc("nora_tool_calls_total", tool="graph_propose", status=status)
        if self.projected:
            clock_projection().note("open_unproven", self.projected)
        return WakeClosed(observed=(("item-1", "x"),))


async def observe(wake, *, evidence=None, metrics=None, monotonic=None):
    receipt = ReflectionReceipt("0" * 64)
    metrics = metrics or Metrics()
    budget = RunBudget(max_requests=20, max_input_bytes=10_000_000, max_output_tokens=10_000,
                       output_reserve=100)
    token = active_run_budget.set(budget)
    try:
        observed = ObservedWake(wake, receipt, metrics=metrics, evidence=evidence or Evidence(),
                                **({"monotonic": monotonic} if monotonic else {}))
        await observed.run(_claim())
    finally:
        active_run_budget.reset(token)
    return receipt


async def test_receipt_rounds_and_attempts():
    receipt = await observe(ScriptedWake([(1, 1), None, (1, 1), (1, 1)]))

    [wake] = receipt.wakes
    assert (wake.rounds, wake.attempts) == (3, 4)  # three rounds, one of them retried


async def test_receipt_tokens_and_wall_time():
    clock = iter([100.0, 107.5])

    receipt = await observe(ScriptedWake([(11, 4), (20, 6), (5, 1)]), monotonic=lambda: next(clock))

    [wake] = receipt.wakes
    assert (wake.input_tokens, wake.output_tokens, wake.wall_seconds) == (36, 11, 7.5)


async def test_receipt_served_model_and_operations():
    metrics = Metrics()
    wake = ScriptedWake([(1, 1)], metrics=metrics, calls=("ok", "ok", "refused"))

    receipt = await observe(wake, metrics=metrics)

    [record] = receipt.wakes
    assert record.served_models == (SERVED,)
    assert record.operations == {"admitted": 2, "refused": 1, "unavailable": 0}


async def test_receipt_leak_counts():
    evidence = Evidence()
    texts = ("2026-10-01T00:00:00Z earlier", "2026-10-02T01:00:00Z later",
             "2026-10-02 Fri 12:00 later in the render zone")

    receipt = await observe(ScriptedWake([(1, 1)], evidence=evidence, texts=texts),
                            evidence=evidence)

    [wake] = receipt.wakes
    assert (wake.leaks["requests"], wake.leaks["iso"], wake.leaks["stamp"]) == (3, 1, 1)


async def test_receipt_carries_apply_times_and_the_wake_clock_projection():
    receipt = await observe(ScriptedWake([(1, 1)], projected=("row-a", "row-b")))
    tables = {"media_objects": {"status": "ok", "apply_time": "2026-09-29T00:00:00+00:00"}}

    receipt.take_apply_times([{"kind": "apply_times", "tables": tables}])

    assert receipt.wakes[0].clock_projection["open_unproven"] == 2
    assert receipt.apply_times == {"status": "ok", "tables": tables}


async def test_receipt_apply_times_unknown_unless_recorded_once():
    receipt = ReflectionReceipt("0" * 64)

    receipt.take_apply_times([])

    assert receipt.apply_times["status"] == "unknown"


async def test_a_wake_without_a_run_budget_is_refused():
    observed = ObservedWake(ScriptedWake([]), ReflectionReceipt("0" * 64), metrics=Metrics(),
                            evidence=Evidence())

    with pytest.raises(RunBudgetError, match="run budget"):
        await observed.run(_claim())
