"""What a speech, picture or video call measures of itself, from the provider's own answer."""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from aiohttp import web

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.app.usage_api import declared_tool
from nora.calls.app.host_call import _ways
from nora.calls.app.pass_stream import FROM_HOST, Spent
from nora.domain.graph_stimuli import (
    DEFAULT_EMISSION,
    STIMULUS_KINDS,
    GraphStimulus,
    wake_kind,
)
from nora.domain.usage import Measured, ModelCall, keep_usage
from nora.domain.video import VideoRequest
from nora.infra.image_gen.gpt_image import GptImageGenerator
from nora.infra.image_gen.openai_api_adapter import OpenAIImageGenerator
from nora.infra.image_gen.vertex_adapter import VertexImageGenerator
from nora.infra.speech import SenseVoiceTranscriber
from nora.infra.tts import MiniMaxTtsSpeaker
from nora.infra.tts_vertex import VertexTtsSpeaker
from nora.infra.video_gen import MiniMaxVideoBackend
from nora.memory.wire import WAKE_VERB_NAMES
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
    assert [call.error_type for call in took] == ["rate_limited", "provider_error"]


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


def _raised(status: int) -> BaseException:
    """As the agent's framework hands it on: its own error, with the client's as its cause."""
    error = RuntimeError("generated private text")
    error.__cause__ = httpx.HTTPStatusError(
        "generated", request=httpx.Request("POST", "https://example.org"),
        response=httpx.Response(status))
    return error


@pytest.mark.parametrize(("error", "reason"), [
    (_raised(429), "rate_limited"), (_raised(503), "provider_error"),
    (_raised(504), "provider_timeout"),
    (httpx.ConnectError("generated"), "provider_error"), (TimeoutError(), "provider_timeout"),
    (httpx.ReadTimeout("generated"), "provider_timeout"), (KeyError("generated"), "error"),
    (asyncio.CancelledError(), "error"), (None, None)])
def test_a_call_keeps_why_it_failed_as_far_as_that_is_proved(took, error, reason):
    Measured("remembering", "m").end(error)
    assert [call.error_type for call in took] == [reason]
    assert "generated" not in repr(took)


@pytest.mark.parametrize(("status", "body", "reason"), [
    (429, {}, "rate_limited"), (504, {}, "provider_timeout"), (500, {}, "provider_error"),
    (200, {"base_resp": {"status_code": 1004}}, "provider_error")])
async def test_speech_and_film_say_what_the_provider_answered(took, status, body, reason):
    sent = _answers(status, body)
    await MiniMaxTtsSpeaker(api_key="k", voice="v", transport=sent).speak(text="hello")
    await MiniMaxVideoBackend(
        api_key="k", model="film", resolution="480P", duration_seconds=15, ratio="3:4",
        metrics=Metrics(), transport=sent).start(VideoRequest(prompt="a cat"))
    assert [call.error_type for call in took] == [reason, reason]


async def _late(_: web.Request) -> web.Response:
    await asyncio.sleep(3600)
    return web.Response()


async def _busy(_: web.Request) -> web.Response:
    return web.json_response({}, status=429)


@pytest.mark.parametrize(("answers", "reason"), [
    (_late, "provider_timeout"), (_busy, "rate_limited"), (None, "provider_error")])
async def test_pictures_and_hearing_say_why_the_provider_gave_nothing(
    took, aiohttp_server, answers, reason,
):
    app = web.Application()
    if answers is not None:
        app.router.add_post("/{path:.*}", answers)
    server = await aiohttp_server(app)
    url = str(server.make_url("")).rstrip("/")
    if answers is None:
        await server.close()  # nobody listens there now
    seconds = 0.2 if answers is _late else 30.0
    drawn = await OpenAIImageGenerator(
        api_key="k", base_url=url, model="gpt", standard_quality="medium", high_quality="high",
        timeout_seconds=seconds, max_reference_images=None).generate(prompt="a cat")
    heard = await SenseVoiceTranscriber(
        endpoint=url, model="ear", timeout_seconds=seconds,
    ).transcribe(data=b"RIFF", media_type="audio/wav")
    assert (drawn.status, heard.available) == ("unavailable", False)
    assert [(call.job, call.error_type) for call in took] == [
        ("drawing", reason), ("listening", reason)]


def test_every_tool_of_hers_declares_what_it_is_about_and_whether_it_changes_anything():
    for name, tool in (NATIVE_TOOLS | WAKE_VERB_NAMES).items():
        assert (tool.for_people is None) != (tool.plumbing_of is None), name
        assert declared_tool(name) is tool
    assert WAKE_VERB_NAMES["graph_propose"].does == "changes"
    assert not NATIVE_TOOLS["tool_load"].looks_up
    assert NATIVE_TOOLS["graph_read"].looks_up


def test_everything_that_can_wake_her_has_a_kind_people_know():
    def kind(what: str, source: str, event: str | None = None) -> str:
        return wake_kind(GraphStimulus("u", what, "g", datetime.now(UTC), source, event_kind=event))

    for what in set(STIMULUS_KINDS) - {"new_item", "strong_cue"}:
        assert kind(what, "generated") != "other", what
    for source in set(DEFAULT_EMISSION) - {
            "social_poll", "fetched_pages", "platform_observation", "aggregate_crossing"}:
        assert kind("new_item", source) != "other", source
    assert kind("strong_cue", "messages") == "message"
    assert [kind("new_item", "platform_observation", event)
            for event in ("reaction", "membership", "offer")] == [
        "message_changed", "room_changed", "other"]
