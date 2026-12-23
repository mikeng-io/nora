"""What the reply guard changes in a turn, seen through the real SDK loop: a call that keeps
failing the same way, and a send that names the room it is already in."""

import json
from types import SimpleNamespace

import pytest

from nora.agent import factory
from nora.agent.guards import ReplyGuard
from nora.agent.ports import ToolSpec, adapt
from nora.app.agent_runner import LiveAgentRunner
from nora.domain.identity import room_handle
from nora.domain.models import ConversationTarget
from nora.domain.rollup import room_key
from nora.engagement.stages import deliver
from nora.obs.metrics import Metrics
from tests.fakes import FixedModelSource
from tests.unit.test_agent_runner_follow_up import _ctx, _doctrine, _ScriptedModel

HERE = "room:generated-here"
RETRY = factory.build_retry_policy(timeout_seconds=30.0)


async def _run(
    model: _ScriptedModel, answers: list[str], *, here: str | None = None, turns: int = 8,
):
    """Run a turn whose `message_send` gives these answers, then says it was sent."""
    called, metrics = [], Metrics()

    async def send(text: str = "", room: str | None = None) -> str:
        called.append({"text": text, "room": room})
        return answers.pop(0) if answers else "sent"

    guard = ReplyGuard(
        conversation_id="g1", budgets={"message_send": 9}, terminal=frozenset({"message_send"}),
        metrics=metrics, deliverer=SimpleNamespace(delivered=False, exhausted=False), here=here)
    stop, text, _trace = await LiveAgentRunner(
        models=FixedModelSource(model), retry=RETRY,
    ).invoke(
        doctrine=_doctrine(), pre_fill=[], guard=guard, tag_message="<summons/>",
        tools=[adapt(ToolSpec(name="message_send", description="", schema={}, call=send,
                              budget=9))],
        limits={"turns": turns, "output_tokens": 12_000, "total_tokens": 64_000},
        ctx=_ctx(), trace_attributes={})
    return stop, text, called, metrics


def _results(messages: list[dict]) -> list[list[str]]:
    return [[part["text"] for part in block["toolResult"]["content"]]
            for message in messages for block in message["content"] if "toolResult" in block]


REFUSED = json.dumps({"status": "refused", "note": "Give the time."})


async def test_the_second_time_it_is_told_and_after_the_third_the_turn_ends_with_a_draft():
    model = _ScriptedModel([("tool", "message_send")] * 3 + [("text", "I could not set it.")],
                           reply_send_input='{"text": "a"}')
    stop, text, called, metrics = await _run(model, [REFUSED] * 9)
    assert len(called) == 3
    # The fourth call to the model is the draft, over what the three calls answered.
    assert (len(model.seen), stop, text) == (4, "limit_turns", "I could not set it.")
    first, second, third = _results(model.seen[-1])
    assert first == [REFUSED] and third == [REFUSED]
    assert second[0] == REFUSED and "failed twice" in second[1]
    assert metrics.get("nora_guard_vetoes_total", rule="same-failure") == 1


async def test_input_the_sdk_itself_turns_down_counts_as_well():
    model = _ScriptedModel([("tool", "message_send")] * 5 + [("text", "late")],
                           reply_send_input='{"text": ["not", "text"]}')
    stop, _text, called, _metrics = await _run(model, [])
    assert (called, len(model.seen), stop) == ([], 4, "limit_turns")


@pytest.mark.parametrize("answers", [
    pytest.param([json.dumps({"status": "refused", "note": str(n)}) for n in range(3)],
                 id="another-reason-each-time"),
    pytest.param([json.dumps({"status": "nothing_found"})] * 3, id="nothing-found-is-an-answer"),
])
async def test_anything_else_goes_on(answers):
    model = _ScriptedModel([("tool", "message_send")] * 4, reply_send_input='{"text": "a"}')
    _stop, _text, called, metrics = await _run(model, answers)
    assert len(called) == 4
    assert metrics.get("nora_guard_vetoes_total", rule="same-failure") == 0


@pytest.mark.parametrize(("named", "reaches", "calls"), [
    pytest.param(HERE, None, 1, id="this-room-is-a-reply-and-ends-the-turn"),
    pytest.param("room:generated-other", "room:generated-other", 2, id="another-room-does-not"),
])
async def test_her_own_room_named_is_the_same_as_none(named, reaches, calls):
    sent = json.dumps({"text": "hello", "room": named})
    model = _ScriptedModel([("tool", "message_send"), ("text", "done")], reply_send_input=sent)
    _stop, _text, called, _metrics = await _run(model, [], here=HERE)
    assert called == [{"text": "hello", "room": reaches}]
    assert len(model.seen) == calls


def test_the_guard_of_a_turn_knows_its_room_by_the_id_the_prompt_shows():
    target = ConversationTarget("telegram", "-1009000000001", "group")
    handle = deliver.build(
        store=None, adapter=None, target=target, doctrine=_doctrine(), canary="", tag_id="tag-1",
        nora_sender_id="nora", conversation_id=target.conversation_id,
        budgets={"message_send": 1}, terminal=("message_send",), metrics=Metrics(),
        audience="tag", composer=None)
    sent = {"text": "hello", "room": room_handle(room_key(target.platform, target.conversation_id))}
    event = SimpleNamespace(cancel_tool=None, tool_use={"name": "message_send", "input": sent})
    handle.guard._before_tool(event)
    assert (event.tool_use["input"], event.cancel_tool) == ({"text": "hello"}, None)


async def test_the_draft_still_comes_when_the_third_failure_is_also_the_last_call_allowed():
    """The limit ends the loop before the guard can. The draft is then no call to cancel, and the
    guard's own words never stand in for hers."""
    model = _ScriptedModel([("tool", "message_send")] * 3 + [("text", "I could not set it.")],
                           reply_send_input='{"text": "a"}')
    stop, text, called, metrics = await _run(model, [REFUSED] * 9, turns=3)
    assert (len(called), len(model.seen)) == (3, 4)
    assert (stop, text) == ("limit_turns", "I could not set it.")
    assert metrics.get("nora_guard_vetoes_total", rule="same-failure") == 0


def test_calls_made_side_by_side_count_once():
    """She saw no answer between them, so three at once are one failure and not three."""
    guard = ReplyGuard(conversation_id="g1", budgets={"place_read": 9}, terminal=frozenset(),
                       metrics=Metrics())

    def ends_after(calls: int) -> bool:
        """One call to the model that asks for the same thing `calls` times."""
        before = SimpleNamespace(cancel=False, agent=None)
        guard._before_model(before)
        guard._after_model(SimpleNamespace(exception=None))
        for number in range(calls):
            guard._after_tool(SimpleNamespace(
                tool_use={"name": "place_read", "toolUseId": str(number), "input": {"name": "a"}},
                result={"status": "success", "content": [{"text": REFUSED}]},
                exception=None, cancel_message=None))
        return bool(before.cancel)

    assert [ends_after(3), ends_after(3), ends_after(1), ends_after(1)] == [
        False, False, False, True]
