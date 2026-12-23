"""Strands drops reasoning blocks from Chat Completions. Carry assistant reasoning under reasoning
because the upstream discards reasoning_content. A reasoning-only message still disappears because
the SDK drops messages without content or tool calls."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from .punctuation import DashFreeOpenAIModel
from .reasoning_strip import (
    CARRIED_REASONING_FIELD,
    REASONING_BLOCK_KEY,
    reasoning_text,
)
from .tool_begun import HeardClient


def carried_reasoning(message: Any) -> str:
    """Return the reasoning carried by an assistant message or an empty string."""
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return ""
    if not isinstance(message.get("content"), list):
        return ""
    return "\n\n".join(
        text for text in (reasoning_text(block) for block in message["content"]) if text
    )


class ReasoningCarryingOpenAIModel(DashFreeOpenAIModel):
    """`DashFreeOpenAIModel` whose request carries each assistant message's
    reasoning as `reasoning`, instead of dropping it."""

    #: Told each tool's name as its call begins to arrive; for one turn, as the model itself is.
    on_tool_begun: Callable[[str], None] | None = None

    @asynccontextmanager
    async def _get_client(self) -> AsyncIterator[Any]:
        async with super()._get_client() as client:
            yield client if self.on_tool_begun is None else HeardClient(client, self.on_tool_begun)

    @classmethod
    def _format_regular_messages(cls, messages: Any, **kwargs: Any) -> list[dict[str, Any]]:
        """Format one message at a time so extracted reasoning stays with its original reply."""
        formatted: list[dict[str, Any]] = []
        for message in messages:
            content = message["content"]
            reasoning = carried_reasoning(message)
            if reasoning:
                message = {
                    **message,
                    "content": [b for b in content if REASONING_BLOCK_KEY not in b],
                }
            part = super()._format_regular_messages([message], **kwargs)
            if reasoning and part:
                # `part[0]` is this message; any further entries are the tool
                # messages the SDK splits out after it.
                part[0][CARRIED_REASONING_FIELD] = reasoning
            formatted.extend(part)
        return formatted
