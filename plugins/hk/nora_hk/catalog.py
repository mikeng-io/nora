"""The plugin's catalogue entries, declared exactly as they were in core."""

from __future__ import annotations

from nora.agent.catalog.model import ForPeople, NativeTool

TOOLS = {
    "transit_read": NativeTool(
        8,
        tool_class="look",
        for_people=ForPeople(
            "places", "Next buses",
            "Checks when the next buses leave.",
        ),
        room_disclosed=True,
        outside=True,
        time_shiftable=False,
        source_tier="confirmed",
        cacheable=True,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
    "weather_read": NativeTool(
        4,
        tool_class="look",
        for_people=ForPeople(
            "other", "Weather",
            "Reads the weather, the forecast and any warnings.",
        ),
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
        for_people=ForPeople(
            "places", "Free parking spaces",
            "Checks how many spaces a car park has free.",
        ),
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
        for_people=ForPeople(
            "places", "Find a car park",
            "Finds the car parks nearest to a place.",
        ),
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
