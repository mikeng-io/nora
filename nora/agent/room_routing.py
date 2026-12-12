"""One lookup tool per name for a pass that covers several rooms.

A lookup answers through one room: its roster, its media, its places. Two tools
cannot share a name, so each call says which room it means and runs on that room's
copy. A call without a known room is refused, never guessed.
"""

import copy
import json
from collections.abc import AsyncGenerator, Mapping, Sequence
from typing import Any

from strands.types._events import ToolResultEvent
from strands.types.tools import AgentTool, ToolSpec, ToolUse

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
                "description": "The room to look in, by the name shown in your context.",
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
                         else f"Name one room: {', '.join(self._rooms)}."),
            })
            return
        async for event in target.stream(
            {**tool_use, "input": arguments}, invocation_state, **kwargs,
        ):
            yield event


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
