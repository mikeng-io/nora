"""The changes to the graph the operator may make: retire what was learned, date a situation, and
hang one open situation under another or take that back."""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from nora.memory.domain.admission_proposals import (
    AddEdge,
    CreateClaim,
    PassContext,
    Proposal,
    Retire,
    Revise,
    RowFacts,
)
from nora.memory.domain.skill_admission import LEARNED_PARTS

#: The part whose end, and whose place under a matter, the operator may give or take back.
DATED_PART = "situation"
#: The edge a situation hangs under a matter by.
HANGS_BY = "draws_on"


def operator_pass(unit: str, operation: UUID) -> PassContext:
    """What the operator's `operation` writes by: no room, no model and no instruction."""
    return PassContext(
        unit, None, False, "operator", "operator", f"operator:{operation}",
        "", "", "", "", "", "", "", "",
    )


def operator_change(
    proposal: Proposal, base: RowFacts | None, context: PassContext, rows: Mapping[str, RowFacts],
) -> bool:
    if context.writer != "operator" or not context.pass_id.startswith("operator:"):
        return False
    if isinstance(proposal, AddEdge):
        ends = (rows.get(proposal.source), rows.get(proposal.target))
        return proposal.type == HANGS_BY and proposal.source != proposal.target and all(
            row is not None and row.part == DATED_PART and row.state == "live" for row in ends)
    if base is None or base.state != "live":
        return False
    if isinstance(proposal, Retire):
        return (base.kind == "edge" and base.edge_type == HANGS_BY) or (
            base.kind == "claim" and base.part in LEARNED_PARTS)
    return (isinstance(proposal, Revise) and isinstance(proposal.replacement, CreateClaim)
            and base.kind == "claim" and base.part == DATED_PART)
