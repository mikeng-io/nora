"""Record each tool call a pass makes, for its deed."""

from __future__ import annotations

import json
import logging
from typing import Any

from strands.hooks import (
    AfterModelCallEvent,
    AfterToolCallEvent,
    BeforeToolCallEvent,
    HookProvider,
    HookRegistry,
)

from nora.agent.catalog.entries import NATIVE_TOOLS, is_own_tool
from nora.agent.catalog.groups import SOCIAL_ACTION_TOOLS
from nora.agent.egress import holds_nothing_barred
from nora.domain.blocks import graph_result_status
from nora.memory import begin_pass_tool, mark_asked_of_people, mark_social_act, record_pass_tool

log = logging.getLogger(__name__)

#: Groups whose tools tell something of a person that they may withdraw, such as where they are.
_OF_PEOPLE = frozenset({"places", "people"})


def _unwrap_tool_status(result: Any, name: str = "") -> str | None:
    """Read the semantic status inside Strands' result envelope."""
    try:
        text = result["content"][0]["text"]
        if status := graph_result_status(name, text):
            return status
        payload = json.loads(text)
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        return None
    return payload.get("status") if isinstance(payload, dict) else None


class PassToolRecorder(HookProvider):
    """Store every call in the active pass; a write that fails is counted, never fatal."""

    def _after_step(self, event: AfterModelCallEvent) -> None:
        """Note a social act before any call of its step runs, so that no send gets ahead of it."""
        answer = event.stop_response
        for block in answer.message["content"] if answer is not None else ():
            if block.get("toolUse", {}).get("name") in SOCIAL_ACTION_TOOLS:
                mark_social_act()

    def _before_pass_tool(self, event: BeforeToolCallEvent) -> None:
        name = event.tool_use["name"]
        if name in NATIVE_TOOLS and NATIVE_TOOLS[name].group in _OF_PEOPLE:
            mark_asked_of_people()
        begin_pass_tool(dict(event.tool_use), native=is_own_tool(name))

    async def _record_pass_tool(self, event: AfterToolCallEvent) -> None:
        try:
            result = event.result
            status = (
                "cancelled" if getattr(event, "cancel_message", None) is not None else
                _unwrap_tool_status(result, event.tool_use["name"]) or result["status"]
            )
            await record_pass_tool(dict(event.tool_use), status, result.get("content", ()),
                                   clean=holds_nothing_barred)
        except Exception:
            log.exception("Pass tool evidence write failed")

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(AfterModelCallEvent, self._after_step)
        registry.add_callback(BeforeToolCallEvent, self._before_pass_tool)
        registry.add_callback(AfterToolCallEvent, self._record_pass_tool)
