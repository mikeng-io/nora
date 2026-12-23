from __future__ import annotations

from nora.agent.catalog.model import ForPeople, NativeTool

TOOLS = {
    "graph_read": NativeTool(
        16,
        tool_class="graph",
        for_people=ForPeople(
            "memory", "Open a memory",
            "Opens one thing she remembers, with what it rests on.",
        ),
        source_tier="remembered",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=3,
    ),
    "graph_search": NativeTool(
        16,
        tool_class="graph",
        for_people=ForPeople(
            "memory", "Search her memory",
            "Searches what she remembers.",
        ),
        source_tier="remembered",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
    "graph_dispute": NativeTool(
        2,
        tool_class="people",
        for_people=ForPeople(
            "memory", "Put a memory right",
            "Takes note when somebody says that something she remembers is wrong, or asks "
            "her to forget it.",
        ),
        side_effect_state="confirmed",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
    ),
    "checkpoint_update": NativeTool(
        2,
        tool_class="runtime",
        read_only=False,
        side_effect_state="confirmed",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=2,
    ),
    "version_list": NativeTool(
        2,
        tool_class="look",
        same_from_any_room=True,
        source_tier="confirmed",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=3,
    ),
    "version_read": NativeTool(
        4,
        tool_class="look",
        same_from_any_room=True,
        source_tier="confirmed",
        read_only=True,
        side_effect_state="none",
        idempotency="idempotent",
        retry="safe",
        output_contract="three_state",
        level=3,
    ),
}
