"""What a revised claim keeps of the version before: every part its writer did not name, but never
what it was called."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any, cast

from nora.domain.names import name_key
from nora.domain.prompt import HKT
from nora.memory.domain.admission_proposals import CreateClaim, Proposal, Revise, RowFacts
from nora.memory.domain.claim_parts import is_a_day
from nora.memory.domain.events import EventPlace, places_from_json

NAMES = ("title", "summary")
KEPT = ("attribute", "value", "sort", "valid_from", "valid_to", "part_of_day", "places",
        "due", "owed_by", "owed_to", "repeats", "prediction", "window_end")


def read_revision(raw: Mapping[str, object]) -> tuple[dict[str, object], frozenset[str]]:
    """The fields a revision gives, and the parts it says nothing about. A part given empty is
    taken away; null says nothing."""
    parts = (*NAMES, *KEPT)
    given = {name: said for name, said in raw.items() if said is not None or name not in parts}
    unnamed = frozenset(name for name in parts if name not in given)
    return {name: said for name, said in given.items()
            if said != "" or name not in ("valid_from", "valid_to")}, unnamed


def with_what_it_keeps(proposal: Proposal, rows: Mapping[str, RowFacts]) -> Proposal:
    """The proposal with what its writer left out, as the claim it revises has it; what is named
    stands as named. Its `unnamed` are then what the writer is told of: a name it lacks, and a
    value that was kept."""
    if not isinstance(proposal, Revise) or not isinstance(proposal.replacement, CreateClaim):
        return proposal
    claim, base = proposal.replacement, rows.get(proposal.base)
    if base is None or not claim.unnamed:
        return proposal
    places = places_from_json(base.parts.get("places"))
    held = {**base.parts, "places": places}
    kept: dict[str, Any] = {name: held.get(name) for name in claim.unnamed.intersection(KEPT)}
    if "valid_from" not in kept and _begins_anew(claim.valid_from, held):
        for name in ("valid_to", "part_of_day"):
            kept.pop(name, None)
    claim = replace(claim, **kept)
    claim = replace(claim, places=_as_found(claim.places, places))
    if claim.value is None or claim.attribute is None:  # neither says anything alone
        claim = replace(claim, attribute=None, value=None)
    if not is_a_day(claim.valid_from):
        claim = replace(claim, part_of_day=None)
    told = {name for name in NAMES if getattr(claim, name) is None and held.get(name) is not None}
    if "value" in kept and claim.value is not None:
        told.add("value")
    return replace(proposal, replacement=replace(claim, unnamed=frozenset(told)))


def with_owed(
    proposal: Proposal, people: Mapping[str, str | None], rows: Mapping[str, RowFacts],
) -> tuple[Proposal, tuple[str, ...]]:
    """The proposal with who owes and is owed by their ids, and which of the two its writer named
    as nobody known here; that one stays empty. Whoever the revised claim held already may stay."""
    claim = proposal.replacement if isinstance(proposal, Revise) else proposal
    if not isinstance(claim, CreateClaim):
        return proposal, ()
    named = {name: said for name in ("owed_by", "owed_to")
             if (said := getattr(claim, name)) is not None}
    if not named:
        return proposal, ()
    base = rows.get(proposal.base) if isinstance(proposal, Revise) else None
    held = base.parts if base is not None else {}
    found = {name: people.get(said) or (said if held.get(name) == said else None)
             for name, said in named.items()}
    claim = replace(claim, **cast("dict[str, Any]", found))
    return (replace(proposal, replacement=claim) if isinstance(proposal, Revise) else claim,
            tuple(name for name, person in found.items() if person is None))


def left_unsaid(proposal: Proposal) -> tuple[tuple[str, ...], tuple[str, str] | None]:
    """The names a revision read here still lacks, and the attribute and value it kept without its
    writer's word."""
    claim = proposal.replacement if isinstance(proposal, Revise) else None
    if not isinstance(claim, CreateClaim):
        return (), None
    kept = (claim.attribute or "", claim.value or "") if "value" in claim.unnamed else None
    return tuple(name for name in NAMES if name in claim.unnamed), kept


def _as_found(
    named: tuple[EventPlace, ...], held: tuple[EventPlace, ...],
) -> tuple[EventPlace, ...]:
    """The named places, each with what was found of it, and its links, in the same town."""
    before = {name_key(place.name): place for place in held}

    def found(place: EventPlace) -> EventPlace:
        was = before.get(name_key(place.name))
        if was is None:
            return place
        if place.town in (None, was.town):
            return was
        return replace(place, entities=() if was.town else was.entities)

    return tuple(map(found, named))


def _begins_anew(begins: datetime | None, held: Mapping[str, Any]) -> bool:
    """Whether a named beginning is of another day than the held one, or past the held end."""
    began, ended = held.get("valid_from"), held.get("valid_to")
    if began is not None and _day(begins) != _day(began):
        return True
    if begins is None or ended is None or (began is not None and ended < began):
        return False  # called off before its day, which naming that day again does not change
    return begins > ended


def _day(at: datetime | None) -> object:
    return at and at.astimezone(HKT).date()
