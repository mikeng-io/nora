from __future__ import annotations

from nora.agent.catalog.model import NativeTool

TOOLS = {
    "activity_read": NativeTool(
        4,
        time_shiftable=False,
        source_tier="confirmed",
        cacheable=False,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "member_list": NativeTool(
        1,
        source_tier="confirmed",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
    "member_search": NativeTool(
        4,
        source_tier="remembered",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
    "member_update": NativeTool(
        4,
        source_tier="confirmed",
        cacheable=False,
        read_only=False,
        side_effect_state="confirmed",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=3,
    ),
}
