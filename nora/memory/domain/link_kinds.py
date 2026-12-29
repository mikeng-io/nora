"""Which link a shown row belongs under, by its kind, where its writer named it under another."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace
from typing import cast

from nora.memory.domain.admission import fields
from nora.memory.domain.admission_proposals import (
    CreateClaim,
    CreateIntention,
    Link,
    Proposal,
    Retire,
    Revise,
)

#: What these are made of is counted, so nothing in them is moved.
_COUNTED = frozenset({"lesson", "skill", "grade"})
#: The links that cannot name such a row, which is evidence.
_SOURCES = frozenset({("about", "item"), ("about", "aggregate"), ("rests_on", "item")})


def in_its_place(
    proposal: Proposal, shown: Collection[str],
) -> tuple[Proposal, dict[str, str]]:
    """The proposal with each such row where it belongs, and what became of it by its ID. A row is
    never dropped but for the one the proposal replaces: whom it may be told to hangs on it. One
    that was not shown stays, for admission to refuse."""
    data = fields(proposal)
    if getattr(data, "part", None) in _COUNTED:
        return proposal, {}
    base = proposal.base if isinstance(proposal, (Revise, Retire)) else None
    moved = {ref: "left out as its own source" for ref in data.citations if ref == base}
    cited = [ref for ref in data.citations if ref != base]
    if isinstance(data, (CreateClaim, CreateIntention)):
        notes = [ref for ref in cited if ref.startswith("claim:") and ref in shown]
        links = []
        for link in data.links:
            kind = link.target.partition(":")[0] if link.target in shown else None
            if link.type == "about" and kind == "claim":
                notes.append(link.target)
            elif (link.type, kind) in _SOURCES:
                cited.append(link.target)
                moved[link.target] = "kept as a citation"
            else:
                links.append(link)
        sources = [ref for ref in cited if ref not in notes]
        committed = isinstance(data, CreateIntention)
        if committed or sources:  # A claim made of notes alone would rest on nothing that happened.
            cited, type_ = sources, "rests_on" if committed else "draws_on"
            held = {link.target for link in links if link.type == type_}
            links += [Link(
                type=type_, source=data.id, target=ref, basis=data.basis,
                reasoning=data.reasoning, confidence=data.confidence,
            ) for ref in dict.fromkeys(notes) if ref not in held]
            moved |= dict.fromkeys(notes, f"kept as what it {type_.replace('_', ' ')}")
            data = replace(data, links=tuple(links))
    if not moved:
        return proposal, {}
    data = replace(data, citations=tuple(dict.fromkeys(cited)))
    placed = replace(proposal, replacement=data) if isinstance(proposal, Revise) else data
    return cast(Proposal, placed), moved
