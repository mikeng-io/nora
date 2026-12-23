from __future__ import annotations

from nora.agent.catalog.model import NativeTool

TOOLS = {
    "subagent_create": NativeTool(
        4,
        tool_class="delegation",
        for_people="Hands a long job to a helper that works in the background.",
        read_only=False,
        side_effect_state="confirmed",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=3,
    ),
    "subagent_list": NativeTool(
        2,
        tool_class="delegation",
        for_people="Lists the jobs in the background.",
        time_shiftable=False,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "subagent_read": NativeTool(
        4,
        tool_class="delegation",
        for_people="Reads how a job in the background is going, or what came of it.",
        time_shiftable=False,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "subagent_cancel": NativeTool(
        2,
        tool_class="delegation",
        for_people="Stops a job in the background.",
        read_only=False,
        side_effect_state="confirmed",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
}
