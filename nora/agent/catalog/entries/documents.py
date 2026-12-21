from __future__ import annotations

from nora.agent.catalog.model import NativeTool

TOOLS = {
    "document_publish": NativeTool(
        12,
        tool_class="shared_work",
        read_only=False,
        side_effect_state="confirmed",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=3,
    ),
    "document_read": NativeTool(
        4,
        tool_class="look",
        as_of=True,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "document_list": NativeTool(
        4,
        tool_class="look",
        time_shiftable=False,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "document_revise": NativeTool(
        4,
        tool_class="shared_work",
        time_shiftable=False,
        read_only=False,
        side_effect_state="confirmed",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
    ),
    "document_set_status": NativeTool(
        4,
        tool_class="shared_work",
        read_only=False,
        side_effect_state="confirmed",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
}
