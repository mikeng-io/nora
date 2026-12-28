"""What the reply guard changes in a turn, seen through the real SDK loop: a call that keeps
failing the same way, and a send that names the room it is already in."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from nora.agent import factory
from nora.agent.guards import ReplyGuard
from nora.agent.ports import ToolSpec, adapt
from nora.app.agent_runner import LiveAgentRunner
from nora.domain import audience
from nora.domain.identity import room_handle
from nora.domain.models import ConversationTarget
from nora.domain.rollup import room_key
from nora.domain.self_presence import KnownRoom, Presence
from nora.engagement.stages import deliver
from nora.obs.metrics import Metrics
from tests.fakes import FixedModelSource
from tests.unit.test_agent_runner_follow_up import _ctx, _doctrine, _ScriptedModel
from tests.unit.test_engagement_pipeline import _build_pipeline, _drain, _msg, _request

HERE = "room:generated-here"
RETRY = factory.build_retry_policy(timeout_seconds=30.0)


async def _run(
    model: _ScriptedModel, answers: list[str], *, here: str | None = None, turns: int = 8,
    gives_up: bool = True,
):
    """Run a turn whose `message_send` gives these answers, then says it was sent."""
    called, metrics = [], Metrics()

    async def send(text: str = "", room: str | None = None) -> str:
        called.append({"text": text, "room": room})
        return answers.pop(0) if answers else "sent"

    guard = ReplyGuard(
        conversation_id="g1", budgets={"message_send": 9}, terminal=frozenset({"message_send"}),
        metrics=metrics, deliverer=SimpleNamespace(delivered=False, exhausted=False), here=here,
        gives_up=gives_up)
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
    assert second[0] == REFUSED and "nothing twice" in second[1]
    assert metrics.get("nora_guard_vetoes_total", rule="same-failure") == 1


async def test_input_the_sdk_itself_turns_down_counts_as_well():
    model = _ScriptedModel([("tool", "message_send")] * 5 + [("text", "late")],
                           reply_send_input='{"text": ["not", "text"]}')
    stop, _text, called, _metrics = await _run(model, [])
    assert (called, len(model.seen), stop) == ([], 4, "limit_turns")


async def test_the_same_search_that_finds_nothing_three_times_ends_the_turn_too():
    model = _ScriptedModel([("tool", "message_send")] * 3 + [("text", "Nothing there.")],
                           reply_send_input='{"text": "a"}')
    stop, text, called, _metrics = await _run(
        model, [json.dumps({"status": "nothing_found"})] * 9)
    assert (len(called), stop, text) == (3, "limit_turns", "Nothing there.")


def _guard(**kw) -> ReplyGuard:
    return ReplyGuard(conversation_id="g1", budgets={"message_send": 9, "graph_search": 9},
                      terminal=frozenset({"message_send"}), metrics=Metrics(), **kw)


NOT_TAKEN = json.dumps({"status": "unavailable", "note": "Nobody saw it."})


def _three_times(
    guard: ReplyGuard, name: str, inputs: list[dict], answer: str = REFUSED,
) -> bool:
    """Whether the turn is ended after these calls, each with the same answer."""
    for tool_input in inputs:
        guard._model_calls += 1
        guard._after_tool(SimpleNamespace(
            tool_use={"name": name, "input": tool_input, "toolUseId": "t"},
            result={"status": "success", "content": [{"text": answer}]}))
    event = SimpleNamespace(cancel=None, agent=None)
    guard._before_model(event)
    return bool(event.cancel)


@pytest.mark.parametrize(("name", "inputs", "answer", "ended"), [
    pytest.param("message_send", [{"text": "a"}, {"text": "b"}, {"text": "c", "more": False}],
                 NOT_TAKEN, True, id="other-words-do-not-help-a-send-nobody-blocked"),
    pytest.param("message_send", [{"text": "a"}, {"text": "b"}, {"text": "c"}],
                 REFUSED, False, id="other-words-can-pass-a-guard"),
    pytest.param("message_send", [{"text": "a"}, {"text": "a", "room": "room:x"}, {"text": "a"}],
                 NOT_TAKEN, False, id="another-room-is-another-send"),
    pytest.param("graph_search", [{"query": "a"}, {"query": "b"}, {"query": "c"}],
                 REFUSED, False, id="another-search-is-another-call"),
])
def test_what_counts_as_the_same_call(name, inputs, answer, ended):
    assert _three_times(_guard(gives_up=True), name, inputs, answer) is ended


@pytest.mark.parametrize(("turn", "ended"), [(audience.TAG, True), (audience.HEARTBEAT, False)])
def test_only_a_turn_that_answers_someone_is_ended(turn, ended):
    """The last draft of any other reaches no one, so ending it could lose a reminder."""
    guard = deliver.build(
        store=None, adapter=None, target=ConversationTarget("telegram", "g1", "group"),
        doctrine=_doctrine(), canary="", tag_id="tag-1", nora_sender_id="nora",
        conversation_id="g1", budgets={"message_send": 9}, terminal=("message_send",),
        metrics=Metrics(), audience=turn, composer=None).guard
    assert _three_times(guard, "message_send", [{"text": "a"}] * 3) is ended


@pytest.mark.parametrize("answers", [
    pytest.param([json.dumps({"status": "refused", "note": str(n)}) for n in range(3)],
                 id="another-reason-each-time"),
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


async def test_a_chat_turn_knows_its_room_by_the_id_the_prompt_shows(monkeypatch):
    """Not by the id a message came by: a Telegram group that grew has two."""
    seen = {}

    class _Runner:
        async def invoke(self, *, guard, tag_message, **_kwargs):
            seen.update(guard=guard, prompt=str(tag_message))

    pipeline, _metrics, _record_store, background = _build_pipeline(runner=_Runner())
    assemble = pipeline._context.assemble

    async def with_presence(**kwargs):
        ctx = await assemble(**kwargs)
        here = KnownRoom("signal", "Home", "the-newer-id", here=True, state="up")
        return replace(ctx, presence=Presence("signal", directory=(here,)))

    monkeypatch.setattr(pipeline._context, "assemble", with_presence)
    await pipeline.run(_request(_msg()))
    await _drain(background)
    shown = room_handle(room_key("signal", "the-newer-id"))
    event = SimpleNamespace(cancel_tool=None, tool_use={
        "name": "message_send", "input": {"text": "hello", "room": shown}})
    seen["guard"]._before_tool(event)
    assert shown in seen["prompt"]
    assert (event.tool_use["input"], event.cancel_tool) == ({"text": "hello"}, None)
    assert _three_times(seen["guard"], "graph_search", [{"query": "a"}] * 3)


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
                       metrics=Metrics(), gives_up=True)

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
