"""Extract authored text and discard private model reasoning."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Final

from nora.memory.domain.exchanges import clip_exchange_text

_PRIVATE = frozenset({
    "reasoning", "reasoningContent", "reasoning_content", "thinking", "redactedThinking",
    "redacted_thinking", "reasoningText", "reasoning_text", "analysis", "hidden_reasoning",
})
_GRAPH_ROWS = frozenset({"rows", "neighbourhood", "other_neighbourhoods"})


#: With a text of Nora's that did not go out and held nothing barred: a fingerprint of who heard its
#: room. They alone may still be told it. Without this mark it is told to nobody.
HEARD_BY: Final = "heard_by"


def kept_draft(texts: list[str], heard_by: str | None) -> list[str] | dict[str, Any]:
    return texts if heard_by is None else {"text": texts, HEARD_BY: heard_by}


def read_draft(kind: object, content: object) -> tuple[object, str | None]:
    """What a pass wrote or called without the mark kept with it, and the mark."""
    if kind == "expression" and isinstance(content, dict):
        return content.get("text"), _mark(content)
    if kind != "tool_call" or not isinstance(content, list) or not content:
        return content, None
    try:
        call = json.loads(content[0])
    except (TypeError, ValueError):
        return content, None
    if not isinstance(call, dict) or HEARD_BY not in call:
        return content, None
    mark = _mark(call)
    del call[HEARD_BY]
    return [json.dumps(call, ensure_ascii=False)], mark


def is_send(output: Mapping[str, Any]) -> bool:
    """Whether a kept pass output is a call that was to send a message."""
    held = output.get("content")
    return (output.get("output_kind") == "tool_call" and isinstance(held, list) and bool(held)
            and str(held[0]).startswith('{"tool": "message_send"'))


def _mark(held: dict[str, Any]) -> str | None:
    mark = held.get(HEARD_BY)
    return mark if isinstance(mark, str) and mark else None


def authored_text(raw: object) -> list[str]:
    if isinstance(raw, str):
        return [raw] if raw else []
    if isinstance(raw, (tuple, list)):
        return [text for item in raw for text in authored_text(item)]
    if not isinstance(raw, Mapping) or raw.get("role", "assistant") != "assistant":
        return []
    if raw.get("type") in _PRIVATE:
        return []
    if "content" in raw:
        return authored_text(raw["content"])
    if isinstance(raw.get("text"), str):
        return authored_text(raw["text"])
    return []


def without_reasoning(value: Any) -> Any:
    if isinstance(value, Mapping):
        if value.get("type") in _PRIVATE:
            return None
        return {key: without_reasoning(item) for key, item in value.items() if key not in _PRIVATE}
    if isinstance(value, (list, tuple)):
        return [without_reasoning(item) for item in value
                if not isinstance(item, Mapping) or item.get("type") not in _PRIVATE]
    return value


def without_graph_rows(tool: str, answers: list[str]) -> list[str]:
    """What a graph tool says of its own work, and any other tool's answers whole. A pass's call is
    itself a graph item, so rows kept with it would come back inside every later read."""
    if not tool.startswith("graph_"):
        return answers
    said = []
    for answer in answers:
        try:
            value = json.loads(answer)
        except ValueError:  # Rows as they were shown.
            continue
        said.append(json.dumps(_without_rows(value), ensure_ascii=False))
    return said


def _without_rows(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _without_rows(item) for key, item in value.items() if key not in _GRAPH_ROWS}
    return [_without_rows(item) for item in value] if isinstance(value, list) else value


def shown_tool_call(content: object, limit: int) -> object:
    """A kept call as a read shows it, in at most `limit` bytes: what was used and how it ended
    first, then the arguments and the answer, so a cut takes their end. An older record may hold
    graph rows."""
    if not isinstance(content, list) or not content or not isinstance(content[0], str):
        return content
    try:
        call = json.loads(content[0])
    except ValueError:
        call = None
    if not isinstance(call, dict):
        return [clip_exchange_text(content[0], limit)]
    long = {key: call.pop(key) for key in ("arguments", "result") if key in call}
    if isinstance(long.get("result"), list):
        long["result"] = without_graph_rows(str(call.get("tool")), long["result"])
    return [clip_exchange_text(json.dumps(call | long, ensure_ascii=False), limit)]
