"""Whose call the spending limit sees: reflection, reviews and workers are background, and a
conversation that starts them stays a conversation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nora.agent import factory
from nora.agent.dreamer import AdaptorBudget
from nora.domain.model_spending import in_background
from nora.domain.ports import JobStatus
from nora.obs.metrics import Metrics
from tests.fakes import FixedModelSource, dreamer_runtime_for
from tests.unit.test_subagent_worker import _request, _Rig, _Script, _until_done


class _Witness(_Script):
    """Answers once and remembers whose call it was."""

    def __init__(self) -> None:
        super().__init__([("text", "done")])
        self.background: list[bool] = []

    async def stream(self, *args: Any, **kwargs: Any) -> Any:
        self.background.append(in_background())
        async for event in super().stream(*args, **kwargs):
            yield event


async def test_reflection_and_reviews_call_the_model_as_background() -> None:
    """Both run on `DreamerRuntime`; its caller is not background once the pass ended."""
    model = _Witness()
    runtime = dreamer_runtime_for(
        models=FixedModelSource(model), metrics=Metrics(),
        retry=factory.RetryPolicy(max_attempts=1, initial_delay=0, max_delay=0))
    await runtime.run_agent(
        system_prompt="s", prompt="p", agent_name="review",
        budget=AdaptorBudget(
            turns=2, total_tokens=1000, output_tokens=1000, timeout_seconds=10.0))
    assert model.background == [True] and not in_background()


async def test_a_sub_agent_calls_the_model_as_background(tmp_path: Path) -> None:
    model = _Witness()
    backend = _Rig(tmp_path).backend(model)
    result = await _until_done(backend, await backend.launch(request=_request()))
    assert result.status is JobStatus.SUCCEEDED
    assert model.background and all(model.background) and not in_background()
