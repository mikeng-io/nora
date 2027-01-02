"""What code corrects in a proposal where the rows it names show the right form."""

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

from nora.memory.domain.admission import fields
from nora.memory.domain.admission_proposals import (
    CreateClaim,
    CreateIntention,
    Link,
    PassContext,
    Proposal,
    Revise,
    RowFacts,
    when_sent,
)

#: Refusals that leave nothing to repair: what was asked for is so already.
UNNEEDED = frozenset({"no_answer_due", "not_open"})
#: What these are made of is counted, so nothing in them is moved.
_COUNTED = frozenset({"lesson", "skill", "grade"})


def put_right(
    proposal: Proposal, rows: Mapping[str, RowFacts], shown: set[str], context: PassContext,
    people: Mapping[str, str | None], zone: ZoneInfo,
) -> tuple[Proposal, tuple[tuple[str, str], ...]]:
    """The proposal with each shown row under the link its kind belongs to and with an end, and what
    was changed. Where it could come to have fewer people or more readers, admission refuses it."""
    data: Any = fields(proposal)
    told: dict[str, str] = {}
    rows = {ref: row for ref, row in rows.items() if ref in shown}
    base = getattr(proposal, "base", None)
    held = rows.get(base or "")
    if not {getattr(data, "part", None), held.part if held else None} & _COUNTED:
        data = _placed(data, base, rows, told)
    if isinstance(data, CreateIntention):
        own = context.occasion != "called" or people.get(data.owed_to) == "nora"
        data = _ending(data, held, told, zone, own=own)
    changed: Any = replace(proposal, replacement=data) if isinstance(proposal, Revise) else data
    return changed, tuple(told.items())


def _belongs(link: str, row: RowFacts | None) -> str | None:
    """`cites` or `note` where a row of this kind cannot stand under the link, else None."""
    if row is not None and row.kind == "claim" and link in ("about", "cites"):
        return "note"
    evidence = row is not None and (row.kind == "item" or row.table == "graph_exchange" or (
        link == "about" and row.kind == "aggregate"))
    return "cites" if evidence and link in ("about", "rests_on") else None


def _placed(data: Any, base: str | None, rows: Mapping[str, RowFacts], told: dict[str, str]) -> Any:
    cited = [ref for ref in data.citations if ref != base]
    if isinstance(data, (CreateClaim, CreateIntention)):
        found = [(link, _belongs(link.type, rows.get(link.target)) if link.target != base else None)
                 for link in data.links]
        about = [where for link, where in found if link.type == "about"]
        # A new row needs somebody left whom it is about. A revision keeps all it had, but only
        # when it names nobody: some of them named would take the others off.
        if any(about) and all(about) is (base is None):
            return data
        notes = [ref for ref in cited if _belongs("cites", rows.get(ref))]
        notes += [link.target for link, where in found if where == "note"]
        sources = [link.target for link, where in found if where == "cites"]
        cited = [ref for ref in cited if ref not in notes] + sources
        type_ = "rests_on" if isinstance(data, CreateIntention) else "draws_on"
        if notes and not cited and type_ == "draws_on":
            return data  # Made of notes alone it would rest on nothing that happened.
        links = {(link.type, link.target): link for link, where in found if where is None}
        for ref in notes:
            links.setdefault((type_, ref), Link(
                type=type_, source=data.id, target=ref, basis=data.basis,
                reasoning=data.reasoning, confidence=data.confidence))
        data = replace(data, links=tuple(links.values()),
                       replace_about=data.replace_about and not any(about))
        told |= dict.fromkeys(sources, "kept as a citation")
        told |= dict.fromkeys(notes, f"kept as what it {type_.replace('_', ' ')}")
    if base in data.citations:
        told[str(base)] = "left out as its own source"
    return replace(data, citations=tuple(dict.fromkeys(cited)))


def _ending(
    data: CreateIntention, held: RowFacts | None, told: dict[str, str], zone: ZoneInfo, *,
    own: bool,
) -> CreateIntention:
    """A plan done only when sent keeps its end. A new one is made up only for Nora's `own`."""
    ends = held.deadline if held else None
    if ((data.condition or (held and held.condition)) != when_sent() or data.deadline
            or data.delivery_mode != "when_it_comes_up"
            or (data.drop_when and data.drop_when.form == "deadline")):
        return data
    with suppress(OverflowError):
        if data.review_time and (own or ends):
            looked_at = data.review_time + timedelta(weeks=1)
            ends = max(ends or looked_at, looked_at)
    if ends is not None:
        told["deadline"] = f"set to {ends.astimezone(zone):%A %Y-%m-%d at %H:%M}, for it to end"
    return replace(data, deadline=ends)
