from __future__ import annotations

from nora.agent.catalog.model import NativeTool

TOOLS = {
    "graph_commit": NativeTool(
        8,
        tool_class="graph",
        for_people="Notes what she means to do, so that it is followed up.",
        side_effect_state="confirmed",
        idempotency="non_idempotent",
        retry="never",
        output_contract="three_state",
        level=3,
    ),
}
