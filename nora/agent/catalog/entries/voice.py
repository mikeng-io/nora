from __future__ import annotations

from nora.agent.catalog.model import NativeTool

TOOLS = {
    "music_play": NativeTool(
        2,
        outside=True,
        side_effect_state="unknown",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
        hot_on=frozenset({"voice"}),
    ),
    "music_cancel": NativeTool(
        2,
        hot_on=frozenset({"voice"}),
        side_effect_state="unknown",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
    ),
    "music_update": NativeTool(
        2,
        side_effect_state="unknown",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
        hot_on=frozenset({"voice"}),
    ),
    "music_read": NativeTool(
        2,
        source_tier="confirmed",
        cacheable=True,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
        hot_on=frozenset({"voice"}),
    ),
}
