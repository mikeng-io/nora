"""An answer she finished but did not send goes out by the real `message_send`, without asking the
model again: the real pipeline, runner, loop, guards, tool and deliverer; the model is scripted."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterable
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest
from strands.models.model import Model

from nora.agent import factory
from nora.agent.finished_answer import MADE_BY_CODE
from nora.agent.guards import Deliverer
from nora.agent.registry import ToolRegistry
from nora.app import agent_runner
from nora.app.agent_runner import LiveAgentRunner
from nora.domain.ports import SendResult
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME
from nora.obs.metrics import Metrics
from tests.fakes import FixedModelSource
from tests.unit.test_engagement_pipeline import _build_pipeline, _drain, _FakeAdapter, _request

ANSWER = "今晚七點半得，**唔使**帶嘢"
SENT = "今晚七點半得，唔使帶嘢"  # as the room gets it
REFUSED = "佢喺 +85298765432 嗰邊"  # a phone number never leaves
RETRY = factory.build_retry_policy(timeout_seconds=30.0)


class ScriptedModel(Model):
    """One step per call: words end the turn (with `stop`), a list of inputs calls `message_send`
    once for each. Keeps the tool choice every call was made under."""

    def __init__(self, *steps: str | list[dict[str, Any]], stop: str = "end_turn") -> None:
        self._steps, self._stop = list(steps), stop
        self.params: dict[str, Any] = {"tool_choice": "required"}
        self.choices: list[Any] = []

    def update_config(self, **model_config: Any) -> None:
        self.params = model_config["params"]

    def get_config(self) -> Any:
        return {"params": self.params}

    async def structured_output(self, output_model: Any, prompt: Any = None, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterable[Any]:
        self.choices.append(self.params["tool_choice"])
        step = self._steps.pop(0)
        yield {"messageStart": {"role": "assistant"}}
        for index, sent in enumerate([] if isinstance(step, str) else step):
            use = {"name": "message_send", "toolUseId": f"t{len(self.choices)}-{index}"}
            yield {"contentBlockStart": {"start": {"toolUse": use}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(sent)}}}}
            yield {"contentBlockStop": {}}
        if isinstance(step, str):
            yield {"contentBlockStart": {"start": {}}}
            yield {"contentBlockDelta": {"delta": {"text": step}}}
            yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": self._stop if isinstance(step, str) else "tool_use"}}
        yield {"metadata": {"usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                            "metrics": {"latencyMs": 1}}}


class Room(_FakeAdapter):
    """Ends each send as told; the last ending goes on."""

    def __init__(self, *endings: SendResult | Exception) -> None:
        super().__init__()
        self._endings = list(endings) or [SendResult(ok=True)]

    async def send(self, **kwargs: Any) -> SendResult:
        await super().send(**kwargs)
        ending = self._endings.pop(0) if len(self._endings) > 1 else self._endings[0]
        if isinstance(ending, Exception):
            raise ending
        return ending


async def _turn(model: ScriptedModel, room: Room | None = None, **pipeline_args: Any):
    room, metrics = room or Room(), Metrics()
    pipeline, _, record_store, background = _build_pipeline(
        runner=LiveAgentRunner(models=FixedModelSource(model), retry=RETRY, metrics=metrics),
        adapter=room, metrics=metrics, **{"timeout_seconds": 30.0, **pipeline_args},
    )
    await pipeline.run(_request())
    await _drain(background)
    [trace] = pipeline._tag_trace_store.saved
    rows = [r for r in await record_store.recent(conversation_id="g1", limit=10) if r.is_nora]
    return room, metrics, trace, rows


def _made(metrics: Metrics, outcome: str) -> float:
    return metrics.get("nora_finished_answers_total", platform="signal", outcome=outcome)


async def test_a_finished_answer_is_her_message_send_without_a_second_model_call():
    model, control = ScriptedModel(ANSWER), ScriptedModel([{"text": ANSWER}])
    room, metrics, trace, [row] = await _turn(model)
    other_room, _, other_trace, [other_row] = await _turn(control)

    assert len(model.choices) == 1
    assert room.texts == other_room.texts and len(room.texts) == 1
    # The message, its row and the turn's outcome are those of a send the model made.
    assert (row.body, row.sender_id, row.delivery_status) == (
        other_row.body, other_row.sender_id, other_row.delivery_status)
    assert trace.outcome == other_trace.outcome == TOOL_DELIVERY_OUTCOME
    assert trace.sent_message_ids == other_trace.sent_message_ids and trace.sent_message_ids
    assert _made(metrics, "sent") == 1 and metrics.get("nora_recovered_replies_total") == 0
    # Only the id says who made the call; her words are in it as she wrote them.
    [use] = [b["toolUse"] for m in trace.messages for b in m["content"] if "toolUse" in b]
    assert use["toolUseId"].startswith(MADE_BY_CODE)
    assert (use["name"], use["input"]) == ("message_send", {"text": ANSWER})


async def test_a_heads_up_is_not_the_answer():
    model = ScriptedModel([{"text": "let me check", "heads_up": True}], ANSWER)
    room, metrics, _, rows = await _turn(model)
    assert len(room.texts) == len(rows) == 2 and room.texts[0] == "let me check"
    assert _made(metrics, "sent") == 1
    # The answer is still owed, so the model is still asked for a tool.
    assert model.choices == ["required", "required"]


async def test_after_an_answer_nothing_more_is_sent_and_the_choice_is_free():
    model = ScriptedModel([{"text": "yes", "more": True}], "a second thought")
    room, metrics, _, _ = await _turn(model)
    assert room.texts == ["yes"] and model.choices == ["required", "auto"]
    assert _made(metrics, "sent") == _made(metrics, "not_sent") == 0


async def test_a_heads_up_after_an_answer_asks_for_a_tool_again():
    model = ScriptedModel(
        [{"text": "yes", "more": True}], [{"text": "one more thing", "heads_up": True}], ANSWER)
    await _turn(model)
    assert model.choices == ["required", "auto", "required"]


async def test_a_draft_after_a_heads_up_may_not_call_a_tool():
    """The turn is cut off with the answer still owed; the call that drafts it asks for words."""
    ahead = [{"text": "still looking", "heads_up": True}]
    model = ScriptedModel([{"text": "yes", "more": True}], ahead, ahead, ahead, ANSWER)
    room, metrics, _, _ = await _turn(model)
    assert model.choices[-1] == "none"
    assert len(room.texts) == 5
    assert metrics.get("nora_budget_drafts_delivered_total", reason="limit_turns") == 1


async def test_a_check_that_stops_the_answer_stops_it_for_good():
    """One refusal: recovery does not try the same words again."""
    room, metrics, trace, rows = await _turn(ScriptedModel(REFUSED))
    assert room.texts == [] and rows == []
    assert trace.outcome == "vetoed" and trace.sent_message_ids == ()
    assert _made(metrics, "not_sent") == 1
    assert metrics.get("nora_silent_failures_total", reason="egress_block",
                       platform="signal", audience="tag") == 1


@pytest.mark.parametrize("ending", [SendResult(ok=False, uncertain=True), RuntimeError("lost")],
                         ids=["uncertain", "raised"])
async def test_a_send_in_doubt_is_never_repeated(ending):
    room, metrics, _, _ = await _turn(ScriptedModel(ANSWER), Room(ending, SendResult(ok=True)))
    assert len(room.texts) == 1
    assert _made(metrics, "in_doubt") == 1 and metrics.get("nora_recovered_replies_total") == 0


async def test_a_model_that_repeats_a_send_that_raised_is_not_heard_twice():
    """The tool used to say that nobody saw it and that she may try once more."""
    room, _, _, _ = await _turn(
        ScriptedModel([{"text": ANSWER}], [{"text": ANSWER}], "done"),
        Room(RuntimeError("lost"), SendResult(ok=True)))
    assert len(room.texts) == 1


async def test_her_own_send_in_doubt_is_not_repeated_by_code():
    room, metrics, _, _ = await _turn(
        ScriptedModel([{"text": ANSWER, "more": True}], ANSWER),
        Room(SendResult(ok=False, uncertain=True), SendResult(ok=True)))
    assert len(room.texts) == 1
    assert _made(metrics, "sent") == metrics.get("nora_recovered_replies_total") == 0


async def test_a_heads_up_in_doubt_still_leaves_the_answer_to_send():
    room, metrics, _, _ = await _turn(
        ScriptedModel([{"text": "let me check", "heads_up": True}], ANSWER),
        Room(SendResult(ok=False, uncertain=True), SendResult(ok=True)))
    assert len(room.texts) == 2 and _made(metrics, "sent") == 1


async def test_a_send_the_platform_refused_is_left_to_recovery():
    room, metrics, trace, _ = await _turn(
        ScriptedModel(ANSWER), Room(SendResult(ok=False), SendResult(ok=True)))
    assert len(room.texts) == 2 and trace.outcome == "recovered"
    assert _made(metrics, "not_sent") == metrics.get("nora_recovered_replies_total") == 1


async def test_only_a_turn_she_ended_herself_sends_its_words():
    room, metrics, _, _ = await _turn(ScriptedModel(ANSWER, stop="stop_sequence"))
    assert room.texts == [] and _made(metrics, "sent") == _made(metrics, "not_sent") == 0


async def test_the_text_of_a_cancelled_call_is_not_her_answer():
    """Every send is refused until none is left; the guard then ends the turn in its own words."""
    cap = ToolRegistry().budgets()["message_send"]
    model = ScriptedModel([{"text": f"{REFUSED} {i}"} for i in range(cap)])
    room, metrics, _, _ = await _turn(model)
    assert room.texts == [] and _made(metrics, "not_sent") == 0


def _time_ends_at(monkeypatch, there: asyncio.Event) -> list[float]:
    """The call's time is over once `there` is set. Gives the limits Nora asked for."""
    limits: list[float] = []

    async def wait_for(call, limit):
        limits.append(limit)
        async with asyncio.timeout(None) as time:
            async def end() -> None:
                await there.wait()
                time.reschedule(asyncio.get_running_loop().time())

            ending = asyncio.ensure_future(end())
            try:
                return await call
            finally:
                ending.cancel()

    monkeypatch.setattr(agent_runner, "asyncio", SimpleNamespace(
        **{**vars(asyncio), "wait_for": wait_for}))
    monkeypatch.setattr(agent_runner, "seconds_left", lambda: 12.0)
    return limits


def _slow_first(monkeypatch, wait) -> None:
    """What `message_send` waits for before the wire, the first time it is asked."""
    ready, asked = Deliverer._hold_confirmed, []

    async def slow(self):
        asked.append(self)
        if len(asked) == 1:
            await wait()
        return await ready(self)

    monkeypatch.setattr(Deliverer, "_hold_confirmed", slow)


async def test_a_call_that_waits_too_long_before_the_wire_leaves_the_words_to_recovery(
    monkeypatch,
):
    waits, late = asyncio.Event(), asyncio.Event()

    async def wait():
        waits.set()
        await late.wait()

    _slow_first(monkeypatch, wait)
    limits = _time_ends_at(monkeypatch, waits)
    room, metrics, trace, _ = await _turn(ScriptedModel(ANSWER))
    late.set()
    await asyncio.sleep(0.05)  # The call was ended: what it waited for sends nothing afterwards.
    assert room.texts == [SENT] and trace.outcome == "recovered"
    assert _made(metrics, "not_sent") == 1
    assert limits == [12.0 - agent_runner.SEND_SECONDS]  # recovery keeps the time of one send


async def test_a_call_that_waits_within_its_time_sends_the_answer(monkeypatch):
    _slow_first(monkeypatch, partial(asyncio.sleep, 0.05))
    monkeypatch.setattr(agent_runner, "seconds_left", lambda: 60.0)
    room, metrics, trace, _ = await _turn(ScriptedModel(ANSWER))
    assert room.texts == [SENT] and trace.outcome == TOOL_DELIVERY_OUTCOME
    assert _made(metrics, "sent") == 1


async def test_a_call_ended_on_the_wire_is_not_repeated(monkeypatch):
    on_the_wire = asyncio.Event()

    class Hanging(Room):
        async def send(self, **kwargs: Any) -> SendResult:
            sent = await super().send(**kwargs)
            if len(self.texts) > 1:
                return sent
            on_the_wire.set()
            return await asyncio.Event().wait()

    _time_ends_at(monkeypatch, on_the_wire)
    room, metrics, trace, _ = await _turn(ScriptedModel(ANSWER), Hanging())
    assert len(room.texts) == 1 and trace.outcome != "recovered"
    assert _made(metrics, "in_doubt") == 1


async def test_a_call_that_broke_before_the_wire_leaves_the_words_to_recovery(monkeypatch):
    async def broken():
        raise RuntimeError("no hold to read")

    _slow_first(monkeypatch, broken)
    room, metrics, trace, _ = await _turn(ScriptedModel(ANSWER))
    assert len(room.texts) == 1 and trace.outcome == "recovered"
    assert _made(metrics, "not_sent") == 1


async def test_with_no_time_left_for_a_send_recovery_delivers_after_the_turn():
    room, metrics, trace, _ = await _turn(ScriptedModel(ANSWER), timeout_seconds=4.0)
    assert len(room.texts) == 1 and trace.outcome == "recovered"
    assert _made(metrics, "sent") == 0
