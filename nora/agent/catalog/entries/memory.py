from __future__ import annotations

from nora.agent.catalog.model import NativeTool

TOOLS = {
    "graph_read": NativeTool(
        8,
        source_tier="remembered",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=3,
    ),
    "graph_search": NativeTool(
        8,
        source_tier="remembered",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
    "graph_dispute": NativeTool(
        1,
        side_effect_state="confirmed",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
    ),
    "checkpoint_update": NativeTool(
        1,
        read_only=False,
        side_effect_state="confirmed",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
    "version_list": NativeTool(
        1,
        source_tier="confirmed",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=3,
    ),
    "version_read": NativeTool(
        2,
        source_tier="confirmed",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=3,
    ),
}
