"""What makes a tool call a live story read, and what a record may keep of one.

A story lasts for the turn that opened it. Every record of a turn keeps the receipt
alone: that a story was read, never whose, with which code or question, or what it showed.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from nora.domain.instagram_links import is_story_frame_code, link_shape

STORY_RECEIPT = {"source_kind": "instagram_story"}

#: `instagram_read` is retired; turns saved while it existed still name it.
STORY_TOOLS = frozenset({"social_fetch", "media_fetch", "instagram_read"})

#: True while a story's own pictures are being looked at.
_LOOKING: ContextVar[bool] = ContextVar("nora_story_look", default=False)


@contextmanager
def story_look(story: bool) -> Iterator[None]:
    """Say whether the model calls made inside look at a story."""
    token = _LOOKING.set(story or _LOOKING.get())
    try:
        yield
    finally:
        _LOOKING.reset(token)


def looking_at_story() -> bool:
    return _LOOKING.get()


def asks_for_story(name: str, arguments: object) -> bool:
    """The call alone names a story, so a look with no story result is still caught."""
    if name not in STORY_TOOLS or not isinstance(arguments, dict):
        return False
    if name == "media_fetch":
        return any(is_story_frame_code(arguments.get(key)) for key in ("code", "url"))
    if arguments.get("what") == "story":
        return True
    links = [arguments.get(key) for key in ("link", "url")]
    # social_fetch opens a link pasted without its scheme, so its shape is read with one.
    return any(
        link_shape(link if "://" in link else f"https://{link.strip()}") == "story"
        for link in links if isinstance(link, str)
    )


def is_story_text(text: object) -> bool:
    if not isinstance(text, str):
        return False
    try:
        payload = json.loads(text)
    except ValueError:
        return False
    return _is_story_payload(payload)


def _is_story_payload(payload: object) -> bool:
    return isinstance(payload, dict) and payload.get("source_kind") == "instagram_story"


def is_story_result(content: object) -> bool:
    """Whether a tool result's content blocks carry a story."""
    return isinstance(content, (list, tuple)) and any(
        is_story_text(block.get("text")) or _is_story_payload(block.get("json"))
        for block in content if isinstance(block, dict)
    )


def story_receipt() -> list[dict[str, Any]]:
    return [{"text": json.dumps(STORY_RECEIPT)}]


def _blocks(message: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [block for block in message.get("content") or () if isinstance(block, dict)]


def _story_calls(messages: Sequence[Mapping[str, Any]]) -> frozenset[object]:
    """The ids of the calls that read a story, known by what was asked or what came back."""
    calls = set()
    for block in (block for message in messages for block in _blocks(message)):
        use, result = block.get("toolUse"), block.get("toolResult")
        if isinstance(use, dict) and asks_for_story(use.get("name", ""), use.get("input")):
            calls.add(use.get("toolUseId"))
        if isinstance(result, dict) and is_story_result(result.get("content")):
            calls.add(result.get("toolUseId"))
    return frozenset(calls)


def without_story_content(
    messages: Sequence[Mapping[str, Any]], *, already_read: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """The messages with every story read reduced to its receipt, and whether one was read
    (`already_read`: or before them). Nora's narration goes too: it names whose story it is and
    may repeat it. Every other call stays, and an emptied message keeps its place."""
    calls = _story_calls(messages)
    if not calls and not already_read:
        return [dict(message) for message in messages], False
    return [
        {**message, "content": [
            _receipt(block, calls) for block in _blocks(message)
            if message.get("role") != "assistant" or "toolUse" in block or "toolResult" in block
        ]}
        for message in messages
    ], True


def _receipt(block: dict[str, Any], calls: frozenset[object]) -> dict[str, Any]:
    use, result = block.get("toolUse"), block.get("toolResult")
    if isinstance(use, dict) and use.get("toolUseId") in calls:
        return {"toolUse": {
            "toolUseId": use.get("toolUseId"), "name": use.get("name", ""), "input": {}}}
    if isinstance(result, dict) and result.get("toolUseId") in calls:
        kept = {key: result[key] for key in ("toolUseId", "status") if key in result}
        return {"toolResult": {**kept, "content": story_receipt()}}
    return block
