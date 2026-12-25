"""What a revised claim keeps of the version before: every part its writer did not name, and never
the old words for what may have changed."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from nora.domain.prompt import HKT
from nora.memory.domain.admission_proposals import CreateClaim, Proposal, Revise, RowFacts
from nora.memory.domain.claim_parts import is_a_day

#: What a claim is called and what it states. A revision says them again or has none.
SAID_AGAIN = ("title", "summary", "value")
KEPT = ("attribute", "sort", "valid_from", "valid_to", "part_of_day", "prediction", "window_end")
#: Those a writer takes away by giving them empty.
CAN_GO = frozenset({"attribute", "value", "valid_from", "valid_to", "part_of_day"})


def unnamed_parts(raw: Mapping[str, object]) -> frozenset[str]:
    """The parts a revision says nothing about."""
    return frozenset(name for name in (*SAID_AGAIN, *KEPT) if name not in raw)


def without_emptied(raw: Mapping[str, object]) -> dict[str, object]:
    """The fields of a revision without the parts it takes away."""
    return {name: said for name, said in raw.items()
            if name not in CAN_GO or not (said is None or said == "")}


def with_what_it_keeps(proposal: Proposal, rows: Mapping[str, RowFacts]) -> Proposal:
    """The proposal with what its writer left out, as the claim it revises has it. Its `unnamed`
    are then the parts it should have said again."""
    if not isinstance(proposal, Revise) or not isinstance(proposal.replacement, CreateClaim):
        return proposal
    claim, base = proposal.replacement, rows.get(proposal.base)
    if base is None or not claim.unnamed:
        return proposal
    held, left_out = base.parts, claim.unnamed
    unsaid = {name for name in SAID_AGAIN if name in left_out and held.get(name) is not None}
    if "valid_from" not in left_out and _day(claim.valid_from) != _day(held.get("valid_from")):
        left_out -= {"valid_to", "part_of_day"}  # the last day and the evening of another day
    kept: dict[str, Any] = {name: held.get(name) for name in left_out.intersection(KEPT)}
    claim = _together(replace(claim, unnamed=frozenset(unsaid), **kept))
    return replace(proposal, replacement=claim)


def unsaid(proposal: Proposal) -> tuple[str, ...]:
    """What a revision that was read with `with_what_it_keeps` should have said again."""
    claim = proposal.replacement if isinstance(proposal, Revise) else None
    return tuple(name for name in SAID_AGAIN if name in claim.unnamed) if isinstance(
        claim, CreateClaim) else ()


def _together(claim: CreateClaim) -> CreateClaim:
    """The claim without a value of no attribute, or a part of no day."""
    if claim.value is None or claim.attribute is None:
        claim = replace(claim, attribute=None, value=None)
    if not is_a_day(claim.valid_from):
        claim = replace(claim, part_of_day=None)
    return claim


def _day(begins: object) -> object:
    return begins.astimezone(HKT).date() if isinstance(begins, datetime) else None
