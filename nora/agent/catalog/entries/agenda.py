from __future__ import annotations

from nora.agent.catalog.model import ForPeople, NativeTool

TOOLS = {
    "graph_commit": NativeTool(
        8,
        tool_class="graph",
        for_people=ForPeople(
            "memory", "Note what she means to do",
            "Notes what she means to do, so that it is followed up.",
        ),
        side_effect_state="confirmed",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=3,
    ),
    "offer_create": NativeTool(
        2,
        tool_class="shared_work",
        for_people=ForPeople(
            "chat", "Ask people to choose",
            "Puts a choice to people and closes it once everyone has picked.",
        ),
        side_effect_state="confirmed",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
    ),
}

WAKE_VERB_NAMES = {
    "graph_propose": NativeTool(
        4, tool_class="graph", internal_group="memory",
        side_effect_state="confirmed", idempotency="non_idempotent",
        retry="never", output_contract="three_state", level=3,
    ),
    "graph_commit": TOOLS["graph_commit"],
}
