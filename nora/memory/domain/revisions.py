"""What a revised claim keeps of the version before: every part its writer did not name, but never
what it was called."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from nora.domain.prompt import HKT
from nora.memory.domain.admission_proposals import CreateClaim, Proposal, Revise, RowFacts
from nora.memory.domain.claim_parts import is_a_day

NAMES = ("title", "summary")
KEPT = ("attribute", "value", "sort", "valid_from", "valid_to", "part_of_day",
        "prediction", "window_end")


def read_revision(raw: Mapping[str, object]) -> tuple[dict[str, object], frozenset[str]]:
    """The fields a revision gives, and the parts it says nothing about. A part given empty is
    taken away; null says nothing."""
    parts = (*NAMES, *KEPT)
    given = {name: said for name, said in raw.items() if said is not None or name not in parts}
    unnamed = frozenset(name for name in parts if name not in given)
    return {name: said for name, said in given.items()
            if said != "" or name not in ("valid_from", "valid_to")}, unnamed


def with_what_it_keeps(proposal: Proposal, rows: Mapping[str, RowFacts]) -> Proposal:
    """The proposal with what its writer left out, as the claim it revises has it. Its `unnamed`
    are then what the writer is told of: a name it lacks, and a value that was kept."""
    if not isinstance(proposal, Revise) or not isinstance(proposal.replacement, CreateClaim):
        return proposal
    claim, base = proposal.replacement, rows.get(proposal.base)
    if base is None or not claim.unnamed:
        return proposal
    held = base.parts
    kept: dict[str, Any] = {name: held.get(name) for name in claim.unnamed.intersection(KEPT)}
    began, begins = held.get("valid_from"), claim.valid_from
    if "valid_from" not in kept and began is not None and _day(begins) != _day(began):
        # The last day and the evening belong to the day that it no longer is.
        kept = {name: value for name, value in kept.items()
                if name not in ("valid_to", "part_of_day")}
    if "attribute" not in kept and claim.attribute != held.get("attribute"):
        kept.pop("value", None)
    claim = _in_order(replace(claim, **kept), kept)
    told = {name for name in NAMES if getattr(claim, name) is None and held.get(name) is not None}
    if kept.get("value") is not None:
        told.add("value")
    return replace(proposal, replacement=replace(claim, unnamed=frozenset(told)))


def left_unsaid(proposal: Proposal) -> tuple[tuple[str, ...], str | None]:
    """The names a revision read here still lacks, and the value it kept without its writer's
    word."""
    claim = proposal.replacement if isinstance(proposal, Revise) else None
    if not isinstance(claim, CreateClaim):
        return (), None
    return (tuple(name for name in NAMES if name in claim.unnamed),
            claim.value if "value" in claim.unnamed else None)


def _in_order(claim: CreateClaim, kept: Mapping[str, object]) -> CreateClaim:
    """The claim without a kept end before its beginning, or a part that says nothing alone."""
    if claim.valid_from and claim.valid_to and claim.valid_from > claim.valid_to:
        # What the writer named stands. Called off before its day, it has no day any more.
        if "valid_from" not in kept:
            claim = replace(claim, valid_to=None)
        elif "valid_to" not in kept:
            claim = replace(claim, valid_from=None)
    if claim.value is None or claim.attribute is None:
        claim = replace(claim, attribute=None, value=None)
    return claim if is_a_day(claim.valid_from) else replace(claim, part_of_day=None)


def _day(at: object) -> object:
    return at.astimezone(HKT).date() if isinstance(at, datetime) else None
