from __future__ import annotations

from nora.agent.catalog.model import NativeTool

# The text cap remains configurable through the catalog. The other delivery
# modes keep their own allowances, so relaying cannot spend the reply budget.
MESSAGE_MODE_BUDGETS = {
    "message_send.room": 2,
    "message_send.media": 2,
    "message_send.reaction": 1,
}


TOOLS = {
    "transcript_search": NativeTool(
        8,
        source_tier="remembered",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
    "transcript_read": NativeTool(
        8,
        source_tier="remembered",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="messages",
        level=2,
    ),
    "room_list": NativeTool(
        4,
        time_shiftable=False,
        source_tier="confirmed",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "poll_list": NativeTool(
        2,
        source_tier="remembered",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "poll_read": NativeTool(
        4,
        source_tier="remembered",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "observation_query": NativeTool(
        2,
        source_tier="remembered",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=1,
    ),
    "message_send": NativeTool(
        6,
        terminal=True,
        side_effect_state="unknown",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
    ),
    "gif_search": NativeTool(
        2,
        outside=True,
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
}
