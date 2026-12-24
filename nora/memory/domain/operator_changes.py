"""The changes to a claim the operator may make: retire what was learned, or date a situation."""

from __future__ import annotations

from nora.memory.domain.admission_proposals import (
    CreateClaim,
    PassContext,
    Proposal,
    Retire,
    Revise,
    RowFacts,
)
from nora.memory.domain.skill_admission import LEARNED_PARTS

#: The part whose end the operator may give or take back.
DATED_PART = "situation"


def operator_change(proposal: Proposal, base: RowFacts | None, context: PassContext) -> bool:
    if (context.writer != "operator" or not context.pass_id.startswith("operator:")
            or base is None or base.kind != "claim" or base.state != "live"):
        return False
    if isinstance(proposal, Retire):
        return base.part in LEARNED_PARTS
    return (isinstance(proposal, Revise) and isinstance(proposal.replacement, CreateClaim)
            and base.part == DATED_PART)
