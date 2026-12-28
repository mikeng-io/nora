"""Which ends of a turn say that her model does not answer, over the real Strands loop
(docs/design/web/status.md#whether-her-model-answers)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable
from dataclasses import replace
from typing import Any

import openai
import pytest
from aiohttp import web
from strands.types.exceptions import (
    ContextWindowOverflowException,
    ModelThrottledException,
)

from nora.agent.factory import RetryPolicy, connect, create_model_provider
from nora.agent.guards import ReplyGuard
from nora.agent.ports import ToolSpec, adapt
from nora.app.agent_runner import LiveAgentRunner
from nora.domain.model_answers import PATIENCE_SECONDS, ModelAnswers
from nora.domain.turn_deadline import turn_deadline
from nora.obs.metrics import Metrics
from tests.fakes import FakeClock, FixedModelSource
from tests.unit.test_agent_runner_follow_up import LIMITS, _ctx, _doctrine, _ScriptedModel

ANSWERS, FAILS, UNKNOWN = ("up", None), "since", ("unknown", None)
REFUSED = "refused since"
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
    meanwhile: Any = None  # called while a call that fails is under way

    async def stream(self, messages: Any, *args: Any, **kwargs: Any) -> AsyncIterable[Any]:
        kind, value = self._script[0] if self._script else SAY
        if kind == "error":
            self._script.pop(0)
            self.seen.append([])
            if self.clock is not None:
                self.clock.advance(70)
            if self.meanwhile is not None:
                self.meanwhile()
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
        self.clock, self.key = FakeClock(1_790_000_000.0), "first"
        self.answers = ModelAnswers(self.clock, key=lambda: self.key)

    def said(self) -> Any:
        """What is known once a failure is old enough to tell."""
        self.clock.advance(PATIENCE_SECONDS)
        known = self.answers.known()
        return {"down": FAILS, "refused": REFUSED}.get(known[0], known) if known else known

    async def run(self, *script: tuple[str, Any], tool_fails: bool = False,
                  model: Any = None, message: int = 1) -> Any:
        model = model or _Model(list(script))
        model.entered = asyncio.Event()
        ctx = _ctx()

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
            ctx=replace(ctx, message=replace(ctx.message, timestamp=message)),
            trace_attributes={})
        return model


@pytest.fixture
def turn() -> _Turn:
    return _Turn()


async def _ends_in_error(turn: _Turn, *script: tuple[str, Any]) -> None:
    with pytest.raises(Exception):  # noqa: B017 — which error reaches the caller is not the point
        await turn.run(*script)


@pytest.mark.parametrize("error", [
    ConnectionError("unreachable"), TimeoutError(), _Status(404),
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


async def test_a_key_that_is_turned_away_in_the_middle_of_a_turn_is_why(turn):
    await _ends_in_error(turn, ("error", ModelThrottledException("busy")), ("error", _Status(401)))
    assert turn.answers.known() == ("refused", turn.clock())


#: As the providers answer, each with the words left out that nothing goes by.
_GOOGLE = {"code": 400, "message": "generated", "status": "INVALID_ARGUMENT"}
_WRONG_KEY = {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID",
              "domain": "googleapis.com"}


def _named(code: str, **more: Any) -> dict[str, Any]:
    return {"error": {"message": "generated", "code": code, **more}}


@pytest.mark.parametrize(("status", "body", "at_once", "said"), [
    (400, [{"error": {**_GOOGLE, "details": [_WRONG_KEY]}}], True, REFUSED),
    (400, _named("Arrearage", type="Arrearage"), True, REFUSED),
    (400, [{"error": {**_GOOGLE, "details": [{"reason": "FIELD_INVALID"}, "generated"]}}],
     False, UNKNOWN),
    (400, {"error": {"message": "API_KEY_INVALID Arrearage", "code": "invalid_value"}},
     False, UNKNOWN),
    (400, {"code": "Client specified an invalid argument", "error": "Incorrect API key"},
     False, UNKNOWN),
    (400, "API_KEY_INVALID", False, UNKNOWN), (400, None, False, UNKNOWN),
    (401, _named("invalid_api_key"), True, REFUSED), (401, None, True, REFUSED),
    (402, _named("invalid_request_error"), True, REFUSED),
    (429, _named("credit_balance_exhausted", type="insufficient_quota"), True, REFUSED),
    (429, _named("", details={"error_code": "enforced_spend_limit_reached"}), True, REFUSED),
    (429, _named("rate_limit_exceeded"), False, FAILS),
    # Alibaba's word for too many tokens a minute.
    (429, _named("insufficient_quota"), False, FAILS),
    (403, _named("permission_error"), False, REFUSED), (403, None, False, REFUSED),
    (403, _named("model_not_found"), False, FAILS), (403, _named("access_denied"), False, FAILS),
    (403, _named("403", metadata={"reasons": ["generated"], "flagged_input": "generated"}),
     False, UNKNOWN),
    (403, _named("403", metadata={"patterns": ["generated"]}), False, UNKNOWN),
], ids=["google_key", "arrears", "google_other", "its_words", "xai_key", "no_object", "nothing",
        "401", "401_bare", "402", "openai_money", "anthropic_money", "busy", "alibaba_busy", "403",
        "403_bare", "openai_model", "alibaba_model", "flagged", "injection"])
async def test_what_a_refusal_is_about_is_told_by_its_status_and_code_and_never_by_its_words(
    turn, aiohttp_server, status, body, at_once, said,
):
    async def refuses(_request: web.Request) -> web.Response:
        # The client's own repeats are not the point, and take their time.
        return web.json_response(body, status=status, headers={"x-should-retry": "false"})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", refuses)
    client: Any = connect(address=str((await aiohttp_server(app)).make_url("/v1")),
                          api_key="generated", timeout_seconds=30)
    async with client:
        model = create_model_provider(
            model="generated", max_tokens=100, temperature=0, client=client)
        for message in (1, 2):  # what is about more than one shows with the second
            with pytest.raises((openai.APIStatusError, ModelThrottledException)):
                await turn.run(model=model, message=message)
            assert ((turn.answers.known() or ("",))[0] == "refused") is at_once
    assert turn.said() == said


async def test_one_message_that_is_turned_down_again_and_again_is_not_the_key(turn):
    for _ in range(6):
        with pytest.raises(_Status):
            await turn.run(("error", _Status(403)), message=1)
    assert turn.said() == FAILS
    with pytest.raises(_Status):
        await turn.run(("error", _Status(403)), message=2)
    assert turn.said() == REFUSED


async def test_a_call_under_way_when_another_key_is_given_says_nothing_of_it(turn):
    def renewed() -> None:
        turn.key = "second"
        assert turn.answers.known() == NOT_ASKED

    model = _Model([("error", _Status(401))])
    model.clock, model.meanwhile = turn.clock, renewed
    with pytest.raises(_Status):
        await turn.run(model=model)
    assert turn.said() == NOT_ASKED
    turn.key = "third"  # noticed by the call itself
    model = _Model([("error", _Status(401))])
    model.clock = turn.clock
    with pytest.raises(_Status):
        await turn.run(model=model)
    assert turn.said() == REFUSED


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
