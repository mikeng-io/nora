"""Keep a live story out of the spans Strands writes about a turn.

Strands copies the whole conversation onto every model and cycle span, and each call's
arguments and result onto its tool span. A span that would hold a story says so in
`nora.story.withheld` and carries the receipt instead.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from nora.domain.story_reads import (
    asks_for_story,
    is_story_result,
    looking_at_story,
    story_receipt,
    without_story_content,
)

from .eval_span import capture_active

STORY_WITHHELD = "nora.story.withheld"


def story_withheld(span: Any) -> bool:
    return bool((getattr(span, "attributes", None) or {}).get(STORY_WITHHELD))


def _withhold(span: Any) -> None:
    """Mark the span and those it runs in: the turn's own span ends with the last words said."""
    while span is not None and span.is_recording():
        span.set_attribute(STORY_WITHHELD, True)
        span = getattr(span, "_nora_parent", None)


def _opened(span: Any, parent: Any, *, story: bool) -> Any:
    if span is not None and span.is_recording():
        span._nora_parent = parent
        if story:
            _withhold(span)
    return span


def _ending(span: Any, *messages: Any) -> list[Any]:
    """An ending span's messages without the story; the span is marked when one was read."""
    kept, story = without_story_content(messages, already_read=story_withheld(span))
    if story:
        _withhold(span)
    return kept


def withhold_story_content(tracer: Any) -> None:
    """Put the story rule in front of every tracer method that writes a turn's content.

    An evaluation keeps the content: its cases are fixtures and its sink is the owner's own.
    """
    start_agent, end_agent = tracer.start_agent_span, tracer.end_agent_span
    start_cycle, end_cycle = tracer.start_event_loop_cycle_span, tracer.end_event_loop_cycle_span
    start_model, end_model = tracer.start_model_invoke_span, tracer.end_model_invoke_span
    start_tool, end_tool = tracer.start_tool_call_span, tracer.end_tool_call_span

    def agent_started(messages, *args, **kwargs):
        if capture_active():
            return start_agent(messages, *args, **kwargs)
        kept, story = without_story_content(messages)
        return _opened(start_agent(kept, *args, **kwargs), None, story=story)

    def agent_ended(span, response=None, error=None):
        if response is not None and not capture_active() and story_withheld(span):
            response = dataclasses.replace(
                response, message={**response.message, "content": []},
                interrupts=None, structured_output=None,
            )
        end_agent(span, response, error)

    def cycle_started(invocation_state, messages, parent_span=None, *args, **kwargs):
        if capture_active():
            return start_cycle(invocation_state, messages, parent_span, *args, **kwargs)
        kept, story = without_story_content(messages)
        span = start_cycle(invocation_state, kept, parent_span, *args, **kwargs)
        return _opened(span, parent_span, story=story)

    def cycle_ended(span, message, tool_result_message=None):
        if not capture_active():
            if tool_result_message:
                message, tool_result_message = _ending(span, message, tool_result_message)
            else:
                (message,) = _ending(span, message)
        end_cycle(span, message, tool_result_message)

    def model_started(messages, parent_span=None, *args, **kwargs):
        if capture_active():
            return start_model(messages, parent_span, *args, **kwargs)
        kept, story = ([], True) if looking_at_story() else without_story_content(messages)
        span = start_model(kept, parent_span, *args, **kwargs)
        return _opened(span, parent_span, story=story)

    def model_ended(span, message, *args, **kwargs):
        if not capture_active():
            (message,) = _ending(span, message)
        end_model(span, message, *args, **kwargs)

    def tool_started(tool, parent_span=None, *args, **kwargs):
        story = not capture_active() and asks_for_story(tool["name"], tool["input"])
        span = start_tool({**tool, "input": {}} if story else tool, parent_span, *args, **kwargs)
        return _opened(span, parent_span, story=story)

    def tool_ended(span, tool_result, error=None):
        if tool_result is not None and not capture_active() and (
            story_withheld(span) or is_story_result(tool_result.get("content"))
        ):
            _withhold(span)
            tool_result = {**tool_result, "content": story_receipt()}
        end_tool(span, tool_result, error)

    tracer.start_agent_span, tracer.end_agent_span = agent_started, agent_ended
    tracer.start_event_loop_cycle_span = cycle_started
    tracer.end_event_loop_cycle_span = cycle_ended
    tracer.start_model_invoke_span, tracer.end_model_invoke_span = model_started, model_ended
    tracer.start_tool_call_span, tracer.end_tool_call_span = tool_started, tool_ended
