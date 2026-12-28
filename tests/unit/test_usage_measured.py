"""What a speech, picture or video call measures of itself, from the provider's own answer."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from nora.calls.app.host_call import _ways
from nora.calls.app.pass_stream import FROM_HOST, Spent
from nora.domain.usage import ModelCall, keep_usage
from nora.domain.video import VideoRequest
from nora.infra.image_gen.gpt_image import GptImageGenerator
from nora.infra.image_gen.vertex_adapter import VertexImageGenerator
from nora.infra.tts import MiniMaxTtsSpeaker
from nora.infra.tts_vertex import VertexTtsSpeaker
from nora.infra.video_gen import MiniMaxVideoBackend
from nora.obs.metrics import Metrics

GEMINI = {
    "candidates": [{"content": {"parts": [{"inlineData": {
        "mimeType": "audio/wav", "data": base64.b64encode(b"RIFF").decode()}}]}}],
    "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 300,
                      "thoughtsTokenCount": 40, "totalTokenCount": 352}}


@pytest.fixture
def took() -> list[ModelCall]:
    calls: list[ModelCall] = []
    keep_usage(calls.append)
    return calls


def _answers(status: int, body: Any) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _: httpx.Response(status, json=body))


async def _token(**_: Any) -> str:
    return "t"


SIGN_IN: Any = SimpleNamespace(project_id="nora-project", access_token=_token)


def _numbers(call: ModelCall) -> tuple[Any, ...]:
    return call.job, call.model, call.outcome, call.input_tokens, call.output_tokens


async def test_spoken_and_drawn_by_gemini_tell_their_tokens_with_the_thinking(took):
    await VertexTtsSpeaker(credentials=SIGN_IN, model="voice",
                           transport=_answers(200, GEMINI)).speak(text="hello")
    await VertexImageGenerator(credentials=SIGN_IN, model="brush",
                               transport=_answers(200, GEMINI)).generate(prompt="a cat")
    assert [_numbers(call) for call in took] == [
        ("speaking", "voice", "ok", 12, 340), ("drawing", "brush", "ok", 12, 340)]


async def test_a_refused_call_is_a_failed_one_with_no_tokens(took):
    await VertexTtsSpeaker(credentials=SIGN_IN, model="voice",
                           transport=_answers(429, {})).speak(text="hello")
    await MiniMaxTtsSpeaker(api_key="k", voice="v", model="cn", transport=_answers(
        200, {"base_resp": {"status_code": 1004}})).speak(text="hello")
    assert [_numbers(call) for call in took] == [
        ("speaking", "voice", "failed", None, None), ("speaking", "cn", "failed", None, None)]
    assert [call.error_type for call in took] == ["rate_limited", "refused"]


@pytest.mark.parametrize(("status", "outcome"), [(0, "ok"), (1026, "failed")])
async def test_a_clip_refused_inside_a_good_answer_is_a_failed_call(took, status, outcome):
    await MiniMaxVideoBackend(
        api_key="k", model="film", resolution="480P", duration_seconds=15, ratio="3:4",
        metrics=Metrics(), transport=_answers(
            200, {"task_id": "t", "base_resp": {"status_code": status}}),
    ).start(VideoRequest(prompt="a cat"))
    assert [_numbers(call) for call in took] == [("filming", "film", outcome, None, None)]


def test_what_the_speech_model_does_not_say_of_a_call_is_empty():
    units = {"in_text": 5, "in_audio": 2}
    told = Spent(input_tokens=_ways(units, "in_"), output_tokens=_ways(units, "out_"))
    assert FROM_HOST.validate_json(told.model_dump_json()) == told
    assert (told.input_tokens, told.output_tokens) == (7, None)


@pytest.mark.parametrize(("sent", "told"), [
    ((200, json.dumps({"data": [], "usage": {
        "input_tokens": 50, "input_tokens_details": {"text_tokens": 50},
        "output_tokens": 1056}}).encode()), [("drawing", "gpt", "ok", 50, 1056)]),
    (None, [])])
async def test_a_picture_that_was_never_asked_for_is_no_call(took, sent, told):
    class Lane(GptImageGenerator):
        async def _send(self, payload: Any, endpoint: str) -> Any:
            return sent or self._unavailable("auth")

    await Lane(model="gpt", standard_quality="medium", high_quality="high", timeout_seconds=1,
               max_reference_images=None).generate(prompt="a cat")
    assert [_numbers(call) for call in took] == told


def test_calls_keep_only_the_error_class_even_through_a_provider_wrapper(took):
    from nora.domain.usage import Measured

    for code in (429, 503, 504):
        failure = RuntimeError("generated private text")
        failure.__cause__ = httpx.HTTPStatusError(
            "generated", request=httpx.Request("POST", "https://example.org"),
            response=httpx.Response(code))
        call = Measured("remembering", "m")
        call.end(failure)
        call.end()
    Measured("talking", "m").end(TimeoutError())
    Measured("talking", "m").end()
    assert [call.error_type for call in took] == [
        "rate_limited", "provider_error", "provider_timeout", "provider_timeout", None]
    assert "generated" not in repr(took)


def test_every_native_tool_declares_its_group_and_effect():
    from typing import get_args

    from nora.agent.catalog.entries import NATIVE_TOOLS
    from nora.agent.catalog.entries.agenda import WAKE_VERB_NAMES
    from nora.agent.catalog.model import SIDE_EFFECT_STATES, ToolGroup
    from nora.app.usage_api import _tool

    for name, tool in (NATIVE_TOOLS | WAKE_VERB_NAMES).items():
        kind, does = _tool(name)
        assert kind in get_args(ToolGroup), name
        assert tool.side_effect_state in SIDE_EFFECT_STATES, name
        assert does == ("looks" if tool.side_effect_state == "none" else "changes"), name
        if tool.for_people:
            assert kind == tool.for_people.group, name


async def test_speech_reports_the_http_failure_even_when_it_returns_no_clip(took):
    await MiniMaxTtsSpeaker(api_key="k", voice="v", transport=_answers(429, {})).speak(text="a")
    [call] = took
    assert call.error_type == "rate_limited"


def test_the_agenda_tells_the_kind_of_change_without_its_source_or_words():
    from datetime import UTC, datetime

    from nora.app.usage import _kind
    from nora.domain.graph_stimuli import GraphStimulus

    for kind, source, expected in (
        ("new_item", "messages", "message"), ("strong_cue", "message_edit", "message_changed"),
        ("new_item", "media_item", "file"), ("new_item", "social_item", "post"),
        ("presence_change", "presence_event", "whereabouts"),
        ("new_item", "activity_event", "activity"),
        ("new_item", "platform_observation", "room_changed"),
        ("failed_act", "messages", "own_act"), ("deadline", "messages", "due"),
        ("job_outcome", "jobs", "job"), ("watched_source_changed", "watch", "watched"),
        ("dependency", "claim", "memory"), ("new_item", "generated", "other"),
    ):
        assert _kind(GraphStimulus("unit", kind, "id", datetime.now(UTC), source)) == expected


def test_neither_a_local_error_nor_a_turn_deadline_is_blame_for_the_provider(took):
    import asyncio

    from nora.domain.turn_deadline import turn_deadline
    from nora.domain.usage import Measured

    Measured("talking", "m").end(ValueError())
    Measured("talking", "m").end(httpx.ConnectError("generated"))
    with turn_deadline(0):
        Measured("talking", "m").end(asyncio.CancelledError())
    assert [(c.outcome, c.error_type) for c in took] == [
        ("failed", "error"), ("failed", "provider_error"), ("timeout", "error")]
