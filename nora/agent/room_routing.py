"""One lookup tool per name for a pass that covers several rooms.

A lookup answers through one room: its roster, its media, its places. Two tools
cannot share a name, so each call says which room it means and runs on that room's
copy. A call without a known room is refused, never guessed.
"""

import copy
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from typing import Any

from strands.types._events import ToolResultEvent
from strands.types.tools import AgentTool, ToolSpec, ToolUse

log = logging.getLogger(__name__)

ROOM_ARG = "room"
_ENVELOPE_STATUS = "status"


class RoomRoutedTool(AgentTool):
    """One tool name over each room's own copy of it."""

    def __init__(self, per_room: Mapping[str, Any], rooms: Sequence[str]) -> None:
        super().__init__()
        self._per_room = dict(per_room)
        self._rooms = tuple(rooms)
        base = next(iter(self._per_room.values()))
        self._name: str = base.tool_name
        self._spec: ToolSpec = copy.deepcopy(base.tool_spec)
        schema = self._spec["inputSchema"]["json"]
        # A tool's own `room` gives way: this one already picks the room it reads.
        schema["properties"] = {
            **schema.get("properties", {}),
            ROOM_ARG: {
                "type": "string", "enum": [r for r in self._rooms if r in self._per_room],
                "description": "The room to look in, by the ID in what_you_can_read.",
            },
        }
        schema["required"] = [
            *(name for name in schema.get("required", []) if name != ROOM_ARG), ROOM_ARG,
        ]

    @property
    def tool_name(self) -> str:
        return self._name

    @property
    def tool_spec(self) -> ToolSpec:
        return self._spec

    @property
    def tool_type(self) -> str:
        return "python"

    async def stream(
        self, tool_use: ToolUse, invocation_state: dict[str, Any], **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        arguments = dict(tool_use.get("input") or {})
        room = arguments.pop(ROOM_ARG, None)
        target = self._per_room.get(room) if isinstance(room, str) else None
        if target is None:
            known = isinstance(room, str) and room in self._rooms
            yield _answer(tool_use, {
                "status": "unavailable" if known else "refused",
                "note": ("This room cannot answer that." if known
                         else f"Use one room ID: {', '.join(self._rooms)}."),
            })
            return
        async for event in target.stream(
            {**tool_use, "input": arguments}, invocation_state, **kwargs,
        ):
            yield event


class CheckedTool(AgentTool):
    """One tool whose access is asked again on every call, so a grant revoked midway holds."""

    def __init__(self, tool: Any, allowed: Callable[[], Awaitable[bool]]) -> None:
        super().__init__()
        self._tool = tool
        self._allowed = allowed

    @property
    def tool_name(self) -> str:
        return self._tool.tool_name

    @property
    def tool_spec(self) -> ToolSpec:
        return self._tool.tool_spec

    @property
    def tool_type(self) -> str:
        return "python"

    async def stream(
        self, tool_use: ToolUse, invocation_state: dict[str, Any], **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        try:
            allowed = await self._allowed()
        except Exception:
            log.exception("Lookup access check failed")
            yield _answer(tool_use, {
                "status": "unavailable", "note": "Access to this room could not be checked.",
            })
            return
        if not allowed:
            yield _answer(tool_use, {
                "status": "refused", "note": "This room may no longer be read.",
            })
            return
        async for event in self._tool.stream(tool_use, invocation_state, **kwargs):
            yield event


class UnansweredTool(AgentTool):
    """A tool a replay lists as live lists it and never runs: it knows only today, or it acts.

    The call is recorded like any other; its answer is that this could not be done.
    """

    def __init__(self, tool: Any) -> None:
        super().__init__()
        self._tool = tool

    @property
    def tool_name(self) -> str:
        return self._tool.tool_name

    @property
    def tool_spec(self) -> ToolSpec:
        return self._tool.tool_spec

    @property
    def tool_type(self) -> str:
        return "python"

    async def stream(
        self, tool_use: ToolUse, invocation_state: dict[str, Any], **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        yield _answer(tool_use, {
            "status": "unavailable", "note": "This cannot be reached right now. Nothing was done.",
        })


def route_by_room(per_room: Mapping[str, Sequence[Any]]) -> list[Any]:
    """One tool per name across the rooms' tools; a single room needs the same argument."""
    copies: dict[str, dict[str, Any]] = {}
    for room, tools in per_room.items():
        for tool in tools:
            copies.setdefault(tool.tool_name, {})[room] = tool
    return [RoomRoutedTool(copies[name], tuple(per_room)) for name in sorted(copies)]


def _answer(tool_use: ToolUse, answer: Mapping[str, str]) -> ToolResultEvent:
    envelope: dict[str, Any] = {
        "toolUseId": tool_use.get("toolUseId", "unknown"), _ENVELOPE_STATUS: "success",
        "content": [{"text": json.dumps(answer, ensure_ascii=False)}],
    }
    return ToolResultEvent(envelope)  # type: ignore[arg-type]
