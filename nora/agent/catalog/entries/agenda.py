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
        side_effect_state="confirmed",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=2,
    ),
}
