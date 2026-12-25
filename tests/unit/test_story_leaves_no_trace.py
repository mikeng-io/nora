"""A story somebody opened lasts for that turn: the saved turn and the exported spans keep the
receipt alone, while an ordinary post read in the same turn is recorded in full.

The turn runs through a real Strands agent, so every span here is one the library wrote.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterable
from typing import Any

import pytest
import strands.telemetry.tracer as strands_tracer
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from strands import Agent, tool
from strands.models import Model

from nora.agent.tag_trace_extract import extract_tag_trace
from nora.agent.telemetry import RawSpanRecorder, protect_strands_telemetry
from nora.domain.story_reads import (
    STORY_RECEIPT,
    asks_for_story,
    is_story_result,
    looking_at_story,
    story_look,
    without_story_content,
)
from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME
from nora.obs.metrics import Metrics
from tests.unit.test_instagram_read_readings import _POST_LINK
from tests.unit.test_instagram_read_readings import bridge as bridge
from tests.unit.test_instagram_read_readings import world as world

OWNER = "generated.owner"
CAPTION = "generatedcaption"
SEEN = "generatedvision"
CODE = "igstory-0a1b2c3d4e"
QUESTION = "generatedquestion"
THOUGHT = "generatedthought"
STORY = (OWNER, CAPTION, SEEN, CODE, QUESTION, THOUGHT)

POST_LINK = "https://www.instagram.com/p/GeneratedPost/"
POST_CAPTION = "ordinarycaption"
REPLY = "the reply Nora sent"


@pytest.fixture
def spans(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(strands_tracer.trace_api, "get_tracer_provider", lambda: provider)
    monkeypatch.setattr(strands_tracer, "_tracer_instance", None)
    protect_strands_telemetry()
    yield exporter
    provider.shutdown()


class _Script(Model):
    """Answers each model call with the next step: calls to make, or the closing words."""

    def __init__(self, *steps: list[tuple[str, dict[str, Any]]] | str | Exception) -> None:
        self._steps = list(steps)
        self._calls = 0

    def update_config(self, **model_config: Any) -> None: ...

    def get_config(self) -> dict[str, Any]:
        return {}

    async def structured_output(self, output_model: Any, prompt: Any = None, **kwargs: Any) -> Any:
        raise NotImplementedError

    async def stream(self, messages: Any, *args: Any, **kwargs: Any) -> AsyncIterable[Any]:
        step = self._steps.pop(0)
        if isinstance(step, Exception):
            raise step
        yield {"messageStart": {"role": "assistant"}}
        yield {"contentBlockStart": {"start": {}}}
        yield {"contentBlockDelta": {"delta": {"reasoningContent": {
            "text": f"{THOUGHT} {CAPTION}"}}}}
        yield {"contentBlockStop": {}}
        words = step if isinstance(step, str) else f"opening {OWNER}"
        yield {"contentBlockStart": {"start": {}}}
        yield {"contentBlockDelta": {"delta": {"text": words}}}
        yield {"contentBlockStop": {}}
        for name, arguments in step if isinstance(step, list) else ():
            self._calls += 1
            yield {"contentBlockStart": {"start": {"toolUse": {
                "name": name, "toolUseId": f"call-{self._calls}"}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(arguments)}}}}
            yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "end_turn" if isinstance(step, str) else "tool_use"}}
        yield {"metadata": {
            "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
            "metrics": {"latencyMs": 1},
        }}


@tool
def social_fetch(person: str = "", what: str = "", link: str = "") -> dict:
    """Open an account, a post or a story."""
    if link == POST_LINK:
        return {"status": "ok", "source_kind": "instagram_post", "caption": POST_CAPTION}
    if person == "crash":
        raise RuntimeError(f"{OWNER} {CAPTION}")
    if person == "refused":
        return {"status": "refused", "note": f"{OWNER} is not in this chat"}
    return {**STORY_RECEIPT, "status": "ok", "author": OWNER, "caption": CAPTION, "code": CODE}


@tool
def media_fetch(code: str = "", question: str = "") -> dict:
    """Look at a picture."""
    return {**STORY_RECEIPT, "status": "ok", "code": code, "description": SEEN}


@tool
def web_fetch(url: str) -> dict:
    """Open a page."""
    return {"status": "refused", "note": f"{url} is an Instagram story. Use social_fetch."}


@tool
def message_send(text: str) -> dict:
    """Send words to the chat."""
    return {"status": "ok"}


async def _turn(*steps: Any) -> tuple[Agent, str]:
    """Run one turn; answer the agent and its saved trace as text."""
    agent = Agent(
        model=_Script(*steps), tools=[social_fetch, media_fetch, web_fetch, message_send],
        callback_handler=None,
    )
    try:
        await agent.invoke_async("what is new?")
    except Exception:  # noqa: BLE001 - a failed turn is saved and traced as well
        assert isinstance(steps[-1], Exception)
    trace = extract_tag_trace(
        agent, baseline=0, tag_id="t1", conversation_id="c1", transcript=(),
        outcome=TOOL_DELIVERY_OUTCOME, max_chars=10_000, metrics=Metrics(),
    )
    return agent, json.dumps(trace.messages)


def _exported(spans: InMemorySpanExporter) -> str:
    finished = spans.get_finished_spans()
    assert {"chat", "execute_event_loop_cycle"} <= {span.name for span in finished}
    return "\n".join(span.to_json() for span in finished)


def _held(text: str) -> list[str]:
    return [value for value in STORY if value in text]


@pytest.mark.parametrize("latest", [False, True], ids=["older-names", "latest-names"])
@pytest.mark.parametrize("asked", [
    {"person": OWNER, "what": "story"},
    {"link": f"instagram.com/stories/{OWNER}/"},
    {"person": "refused", "what": "story"},
    {"person": "crash", "what": "story"},
], ids=["read", "by-link", "refused", "crashed"])
async def test_a_story_read_leaves_its_receipt_alone(spans, monkeypatch, latest, asked):
    monkeypatch.setattr(strands_tracer.get_tracer(), "use_latest_genai_conventions", latest)
    _, saved = await _turn(
        [("social_fetch", asked)],
        [("media_fetch", {"code": CODE, "question": QUESTION})],
        [("message_send", {"text": REPLY})],
        f"told them about {CAPTION}",
    )
    exported = _exported(spans)
    assert _held(saved) == []
    assert _held(exported) == []
    for record in (saved, exported):
        assert "instagram_story" in record
        assert REPLY in record


@pytest.mark.parametrize(("name", "asked"), [
    ("media_fetch", {"code": "", "question": f"{QUESTION}, see instagram.com/stories/{OWNER}/12/"}),
    ("web_fetch", {"url": f"https://www.instagram.com/stories/{OWNER}/123/"}),
    ("social_fetch", {"person": OWNER, "what": " Stories"}),
    ("media_fetch", {"code": f"\n{CODE}", "question": QUESTION}),
    ("web_fetch", {"url": f"[this](https://www.instagram.com/stories/{OWNER}/123/)睇下"}),
], ids=["looked-at", "fetched", "misspelt", "code-after-newline", "link-in-words"])
async def test_a_story_asked_of_the_wrong_tool_keeps_no_subject(spans, name, asked):
    _, saved = await _turn([(name, asked)], [("message_send", {"text": REPLY})], "done")
    exported = _exported(spans)
    assert _held(saved) == _held(exported) == []
    assert REPLY in saved


@pytest.mark.parametrize(("name", "asked"), [
    ("message_send", {"text": f"see https://www.instagram.com/stories/{OWNER}/1/"}),
    ("social_fetch", {"person": OWNER, "what": "profile"}),
    ("social_read", {"person": OWNER, "what": "story"}),
    ("web_fetch", {"url": "https://example.test/stories/a/1/"}),
    ("reminder_create", {"text": f"6pm, see https://www.instagram.com/stories/{OWNER}/1/"}),
])
def test_what_is_not_a_live_story_read(name, asked):
    assert not asks_for_story(name, asked)


def test_a_result_nested_too_deep_to_read_is_no_story():
    assert not is_story_result([{"text": "[" * 100_000}])


async def test_a_post_read_beside_a_story_is_recorded_in_full(spans):
    _, saved = await _turn(
        [("social_fetch", {"link": POST_LINK}),
         ("social_fetch", {"person": OWNER, "what": "story"})],
        [("message_send", {"text": REPLY})],
        "done",
    )
    exported = _exported(spans)
    assert _held(saved) == _held(exported) == []
    for record in (saved, exported):
        assert POST_LINK in record
        assert POST_CAPTION in record


async def test_words_written_before_the_story_was_opened_are_not_saved(spans):
    """They name whose story it is. A span that closed before the read keeps its own words."""
    _, saved = await _turn(
        [("social_fetch", {"link": POST_LINK})],
        [("social_fetch", {"person": OWNER, "what": "story"})],
        "done",
    )
    assert _held(saved) == []
    assert POST_CAPTION in saved


async def test_a_turn_without_a_story_is_recorded_as_it_was(spans):
    agent, saved = await _turn([("social_fetch", {"link": POST_LINK})], "it is a post")
    assert json.loads(saved) == agent.messages
    exported = _exported(spans)
    assert "it is a post" in exported and THOUGHT in exported
    assert "nora.story.withheld" not in exported


async def test_a_turn_that_fails_after_a_story_leaves_no_story_in_its_error(spans):
    _, saved = await _turn(
        [("social_fetch", {"person": OWNER, "what": "story"})],
        RuntimeError(f"the provider echoed {CAPTION}"),
    )
    assert _held(saved) == _held(_exported(spans)) == []


async def test_a_cancelled_story_read_keeps_no_subject(spans):
    messages = [
        {"role": "user", "content": [{"text": "what is new?"}]},
        {"role": "assistant", "content": [{"toolUse": {
            "name": "social_fetch", "toolUseId": "c1",
            "input": {"person": OWNER, "what": "story"}}}]},
        {"role": "user", "content": [{"toolResult": {
            "toolUseId": "c1", "status": "error",
            "content": [{"text": f"Tool execution cancelled for {OWNER}"}]}}]},
    ]
    tracer = strands_tracer.get_tracer()
    parent = tracer.start_event_loop_cycle_span({}, messages[:1])
    call = tracer.start_tool_call_span(messages[1]["content"][0]["toolUse"], parent)
    tracer.end_tool_call_span(call, None, None)
    tracer.end_event_loop_cycle_span(parent, messages[1], messages[2])
    assert _held("".join(span.to_json() for span in spans.get_finished_spans())) == []
    assert _held(json.dumps(without_story_content(messages)[0])) == []


@pytest.mark.parametrize("tokens", [None, 3], ids=["usage-unknown", "usage-known"])
def test_a_look_at_a_story_frame_records_no_words(spans, tokens):
    recorder = RawSpanRecorder()
    asked = [{"role": "user", "content": [{"text": QUESTION}]}]
    for story in (True, False):
        with story_look(story):
            span = recorder.start(messages=asked, model_id="vision")
            recorder.finish(
                span, content=SEEN, finish_reason="stop", input_tokens=tokens,
                output_tokens=tokens, total_tokens=tokens, response_model="served",
            )
    look, ordinary = (span.to_json() for span in spans.get_finished_spans())
    assert _held(look) == []
    assert "served" in look
    assert _held(ordinary) == [SEEN, QUESTION]


async def test_only_looks_at_a_story_are_marked_as_one(world, monkeypatch):
    """The first look opens each frame; the second asks about one by its code."""
    marked: list[bool] = []
    describe = world.vision.describe

    async def watched(**asked):
        marked.append(looking_at_story())
        return await describe(**asked)

    monkeypatch.setattr(world.vision, "describe", watched)
    tools = world.tools()
    story = await tools["social_fetch"](platform="instagram", person="Quinn", what="story")
    first, marked[:] = list(marked), []
    await tools["media_fetch"](code=story["items"][0]["code"], question="what colour?")
    second, marked[:] = list(marked), []
    await tools["social_fetch"](platform="instagram", link=_POST_LINK)
    assert first and all(first)
    assert second == [True]
    assert marked and not any(marked)


def test_a_turn_saved_under_the_retired_tool_is_reduced_too():
    saved = [
        {"role": "assistant", "content": [
            {"text": f"opening {OWNER}"},
            {"toolUse": {"name": "instagram_read", "toolUseId": "c1",
                         "input": {"handle": OWNER, "what": "story"}}},
        ]},
        {"role": "user", "content": [{"toolResult": {
            "toolUseId": "c1", "status": "success", "content": [{"text": CAPTION}]}}]},
    ]
    once, found = without_story_content(saved)
    assert found and _held(json.dumps(once)) == []
    assert without_story_content(once)[0] == once
