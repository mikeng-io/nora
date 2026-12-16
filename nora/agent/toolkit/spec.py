from __future__ import annotations

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.model import NativeTool
from nora.agent.ports import ToolSpec


def _spec(name: str, call, *, declared: NativeTool | None = None) -> ToolSpec:
    """One `ToolSpec`, with every declared field taken from the tool catalogue."""
    declared = NATIVE_TOOLS[name] if declared is None else declared
    return ToolSpec(
        name=name,
        description="",
        schema={},
        call=call,
        budget=declared.budget,
        terminal=declared.terminal,
        time_shiftable=declared.time_shiftable,
        # Carry effect, idempotency and retry together so defaults cannot override catalog
        # declarations.
        side_effect_state=declared.side_effect_state,
        idempotency=declared.idempotency,
        retry=declared.retry,
        # Dropping the output contract here would silently disable result validation.
        output_contract=declared.output_contract,
    )
