from __future__ import annotations

from nora.agent.catalog.model import NativeTool

TOOLS = {
    "clock_read": NativeTool(
        8,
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
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
    "tool_load": NativeTool(
        6,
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
        terminal=False,
        time_shiftable=None,
        plugin=True,
        side_effect_state="unknown",
        idempotency="non_idempotent",
        retry="never",
    ),
}
