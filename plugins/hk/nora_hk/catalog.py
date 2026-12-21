"""The plugin's catalogue entries, declared exactly as they were in core."""

from __future__ import annotations

from nora.agent.catalog.model import NativeTool

TOOLS = {
    "weather_read": NativeTool(
        4,
        tool_class="look",
        room_disclosed=True,
        same_from_any_room=True,
        source_tier="confirmed",
        cacheable=True,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "parking_read": NativeTool(
        4,
        tool_class="look",
        room_disclosed=True,
        same_from_any_room=True,
        source_tier="confirmed",
        cacheable=False,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "parking_search": NativeTool(
        6,
        tool_class="look",
        room_disclosed=True,
        outside=True,
        source_tier="confirmed",
        cacheable=False,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
}
