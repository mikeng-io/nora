"""Which ends of a turn say that her model does not answer, over the real Strands loop
(docs/design/web/status.md#whether-her-model-answers)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable
from typing import Any

import openai
import pytest
from aiohttp import web
from strands.types.exceptions import (
    ContextWindowOverflowException,
    ModelThrottledException,
)

from nora.agent.factory import RetryPolicy, connect
from nora.agent.guards import ReplyGuard
from nora.agent.ports import ToolSpec, adapt
from nora.app.agent_runner import LiveAgentRunner
from nora.domain.model_answers import PATIENCE_SECONDS, ModelAnswers
from nora.domain.turn_deadline import turn_deadline
from nora.obs.metrics import Metrics
from tests.fakes import FakeClock, FixedModelSource
from tests.unit.test_agent_runner_follow_up import LIMITS, _ctx, _doctrine, _ScriptedModel

ANSWERS, FAILS, UNKNOWN = ("up", None), "since", ("unknown", None)
NOT_ASKED = ("not_asked", None)
SEND, SAY = ("tool", "message_send"), ("text", "done")


class _Status(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__("generated error text")
        self.status_code = status_code


class _Model(_ScriptedModel):
    """`_ScriptedModel` whose script may also hold an exception to raise, a stop reason, or an
    event to wait on for ever."""

    entered: asyncio.Event
    clock: FakeClock | None = None  # moved 70 s by each call that fails

    async def stream(self, messages: Any, *args: Any, **kwargs: Any) -> AsyncIterable[Any]:
        kind, value = self._script[0] if self._script else SAY
        if kind == "error":
            self._script.pop(0)
            self.seen.append([])
            if self.clock is not None:
                self.clock.advance(70)
            raise value
        if kind == "hangs":
            self.entered.set()
            await asyncio.Event().wait()
        async for event in super().stream(messages, *args, **kwargs):
            if kind == "stops" and "messageStop" in event:
                event = {"messageStop": {"stopReason": value}}
            yield event


class _Turn:
    """One turn after another against the same `ModelAnswers`."""

    def __init__(self) -> None:
        self.clock = FakeClock(1_790_000_000.0)
        self.answers = ModelAnswers(self.clock)

    def said(self) -> Any:
        """What is known once a failure is old enough to tell."""
        self.clock.advance(PATIENCE_SECONDS)
        known = self.answers.known()
        return FAILS if known and known[0] == "down" else known

    async def run(self, *script: tuple[str, Any], tool_fails: bool = False,
                  model: _Model | None = None) -> _Model:
        model = model or _Model(list(script))
        model.entered = asyncio.Event()

        async def send(text: str) -> str:
            if tool_fails:
                raise RuntimeError("generated tool failure")
            return "sent"

        await LiveAgentRunner(
            models=FixedModelSource(model), answers=self.answers,
            retry=RetryPolicy(max_attempts=2, initial_delay=0, max_delay=0),
        ).invoke(
            doctrine=_doctrine(), pre_fill=[], tag_message="synthetic", limits=dict(LIMITS),
            tools=[adapt(ToolSpec(name="message_send", description="", schema={}, call=send,
                                  budget=2))],
            guard=ReplyGuard(conversation_id="summons:1", budgets={"message_send": 2},
                             terminal=frozenset({"message_send"}), metrics=Metrics()),
            ctx=_ctx(), trace_attributes={})
        return model


@pytest.fixture
def turn() -> _Turn:
    return _Turn()


async def _ends_in_error(turn: _Turn, *script: tuple[str, Any]) -> None:
    with pytest.raises(Exception):  # noqa: B017 — which error reaches the caller is not the point
        await turn.run(*script)


@pytest.mark.parametrize("error", [
    ConnectionError("unreachable"), TimeoutError(), _Status(401), _Status(402), _Status(404),
    _Status(500), _Status(503), ModelThrottledException("busy"),
], ids=lambda error: f"{type(error).__name__}{getattr(error, 'status_code', '')}")
async def test_a_turn_that_ends_because_the_model_failed_counts(turn, error):
    await _ends_in_error(turn, ("error", error), ("error", error))
    assert turn.said() == FAILS


@pytest.mark.parametrize("error", [
    _Status(400), _Status(413), _Status(422), ContextWindowOverflowException("too long"),
], ids=lambda error: f"{type(error).__name__}{getattr(error, 'status_code', '')}")
@pytest.mark.parametrize("before", ["nothing", "answers", "fails"])
async def test_a_request_turned_down_for_what_is_in_it_changes_nothing(turn, error, before):
    if before == "answers":
        await turn.run(SAY)
    elif before == "fails":
        await _ends_in_error(turn, ("error", _Status(503)))
    await _ends_in_error(turn, *[("error", error)] * 4)
    assert turn.said() == {"nothing": UNKNOWN, "answers": ANSWERS, "fails": FAILS}[before]


#: As the providers answer: a wrong key at Google and at xAI, an account in arrears at Alibaba.
_GOOGLE = {"code": 400, "message": "generated", "status": "INVALID_ARGUMENT"}
_WRONG_KEY = {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID",
              "domain": "googleapis.com"}


@pytest.mark.parametrize(("body", "said"), [
    ([{"error": {**_GOOGLE, "details": [_WRONG_KEY]}}], FAILS),
    ({"error": {"message": "generated", "type": "Arrearage", "code": "Arrearage"}}, FAILS),
    ([{"error": {**_GOOGLE, "details": [{"reason": "FIELD_INVALID"}, "generated"]}}], UNKNOWN),
    ({"error": {"message": "API_KEY_INVALID Arrearage", "code": "invalid_value"}}, UNKNOWN),
    ({"code": "Client specified an invalid argument", "error": "Incorrect API key"}, UNKNOWN),
    ("API_KEY_INVALID", UNKNOWN), (None, UNKNOWN),
], ids=["google_key", "arrears", "google_other", "its_words", "xai_key", "no_object", "nothing"])
async def test_a_400_counts_where_its_code_says_that_it_is_the_key_or_the_account(
    turn, aiohttp_server, body, said,
):
    async def refuses(_request: web.Request) -> web.Response:
        return web.json_response(body, status=400)

    app = web.Application()
    app.router.add_post("/v1/chat/completions", refuses)
    client: Any = connect(address=str((await aiohttp_server(app)).make_url("/v1")),
                          api_key="generated", timeout_seconds=30)
    async with client:
        with pytest.raises(openai.BadRequestError) as refused:
            await client.chat.completions.create(
                model="generated", messages=[{"role": "user", "content": "x"}], stream=True)
    await _ends_in_error(turn, ("error", refused.value))
    assert turn.said() == said


async def test_the_first_call_that_goes_wrong_ends_that_nothing_was_asked(turn):
    model = _Model([("error", ModelThrottledException("busy")), ("hangs", "")])
    assert turn.answers.known() == NOT_ASKED
    model.entered = asyncio.Event()
    running = asyncio.ensure_future(turn.run(model=model))
    async with asyncio.timeout(60):  # only ends a hang
        while len(model.seen) < 1 or not model.entered.is_set():  # noqa: ASYNC110
            await asyncio.sleep(0)
    assert turn.answers.known() == UNKNOWN, "the turn goes on trying"
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running


async def test_a_call_repeated_inside_the_turn_until_it_is_answered_is_an_answer(turn):
    model = await turn.run(("error", ModelThrottledException("busy")), SAY)
    assert len(model.seen) == 2
    assert turn.said() == ANSWERS


@pytest.mark.parametrize(("then", "said"), [
    (("error", _Status(400)), UNKNOWN), (("stops", "max_tokens"), ANSWERS),
], ids=["turned_down", "cut_short"])
async def test_how_the_last_call_of_a_turn_went_is_what_counts(turn, then, said):
    await _ends_in_error(turn, ("error", ModelThrottledException("busy")), then)
    assert turn.said() == said


@pytest.mark.parametrize("ends", ["end_turn", "content_filtered", "guardrail_intervened"])
async def test_an_answer_she_did_not_want_to_give_is_an_answer(turn, ends):
    await turn.run(("stops", ends))
    assert turn.said() == ANSWERS


async def test_an_answer_that_was_cut_short_is_an_answer(turn):
    await _ends_in_error(turn, ("stops", "max_tokens"))
    assert turn.said() == ANSWERS


async def test_a_tool_that_failed_is_no_failure_of_the_model(turn):
    await turn.run(SEND, SAY, tool_fails=True)
    assert turn.said() == ANSWERS


async def test_a_failure_after_the_person_was_answered_left_nobody_waiting(turn):
    """The guard ends the loop after her answer; a call made anyway may fail."""
    class _Answered(ReplyGuard):
        answer_still_owed = False  # type: ignore[assignment]

    runner = LiveAgentRunner(
        models=FixedModelSource(_Model([("error", _Status(503))])), answers=turn.answers,
        retry=RetryPolicy(max_attempts=1, initial_delay=0, max_delay=0))
    with pytest.raises(_Status):
        await runner.invoke(
            doctrine=_doctrine(), pre_fill=[], tag_message="synthetic", limits=dict(LIMITS),
            tools=[], guard=_Answered(conversation_id="summons:1", budgets={},
                                      terminal=frozenset(), metrics=Metrics()),
            ctx=_ctx(), trace_attributes={})
    assert turn.said() == UNKNOWN


@pytest.mark.parametrize(("script", "seconds", "said"), [
    ((("hangs", ""),), 0, FAILS),
    ((("hangs", ""),), 3_600, NOT_ASKED),
    ((("tool", "message_send"), ("hangs", "")), 0, ANSWERS),
], ids=["out_of_time", "stopped_from_outside", "out_of_time_after_an_answer"])
async def test_a_turn_cut_off_while_it_waits_for_the_model(turn, script, seconds, said):
    """`turn_deadline` is what the pipeline's own limit sets; the cut itself is the same cancel."""
    model = _Model(list(script))
    with turn_deadline(seconds):
        running = asyncio.ensure_future(turn.run(model=model, tool_fails=True))
        async with asyncio.timeout(60):  # only ends a hang
            while not getattr(model, "entered", None):  # noqa: ASYNC110 — made by the turn
                await asyncio.sleep(0)
            await model.entered.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    assert turn.said() == said


async def test_an_outage_began_at_the_first_failing_call_of_the_first_failing_turn(turn):
    first = turn.clock()
    for _ in range(3):
        model = _Model([("error", ModelThrottledException("busy"))] * 2)
        model.clock = turn.clock
        with pytest.raises(ModelThrottledException):
            await turn.run(model=model)
        assert len(model.seen) == 2
    assert turn.answers.known() == ("down", first + 70)


async def test_a_call_that_she_was_not_allowed_to_make_says_nothing(turn):
    """The guard's veto ends the loop before the model is asked."""
    class _Stops(ReplyGuard):
        def _before_model(self, event: Any) -> None:
            event.cancel = "generated veto"

    model = _Model([SAY])
    await LiveAgentRunner(
        models=FixedModelSource(model), answers=turn.answers,
        retry=RetryPolicy(max_attempts=1, initial_delay=0, max_delay=0),
    ).invoke(
        doctrine=_doctrine(), pre_fill=[], tag_message="synthetic", limits=dict(LIMITS), tools=[],
        guard=_Stops(conversation_id="summons:1", budgets={}, terminal=frozenset(),
                     metrics=Metrics()),
        ctx=_ctx(), trace_attributes={})
    assert model.seen == [] and turn.said() == NOT_ASKED
