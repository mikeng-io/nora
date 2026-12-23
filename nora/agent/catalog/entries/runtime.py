from __future__ import annotations

from nora.agent.catalog.model import NativeTool

TOOLS = {
    "clock_read": NativeTool(
        8,
        tool_class="look",
        for_people="Checks the current date and time.",
        room_disclosed=True,
        same_from_any_room=True,
        as_of=True,
        time_shiftable=False,
        source_tier="confirmed",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        level=1,
    ),
    "math_run": NativeTool(
        16,
        tool_class="look",
        for_people="Works out a calculation exactly.",
        room_disclosed=True,
        same_from_any_room=True,
        as_of=True,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
    "tool_load": NativeTool(
        6,
        tool_class="runtime",
        for_people="Fetches a tool that she does not keep at hand.",
        terminal=False,
        time_shiftable=None,
        read_only=True,
        source_tier=None,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
    "skills": NativeTool(
        4,
        tool_class="runtime",
        for_people="Opens one of her skills when a task calls for it.",
        terminal=False,
        time_shiftable=None,
        per_pass=True,
        # Reads only, but not `read_only`: that flag is the ceiling unattended research may be
        # granted, and the Dreamer has no skill layer.
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
}
