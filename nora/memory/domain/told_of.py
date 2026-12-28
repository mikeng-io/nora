"""Which acquaintances a new row tells something of, and so whom it may be closed to one day
(docs/design/cognition/acquaintances.md). Code adds it; whoever writes the row only says that an
entity is a person who is no member, or that one of them is a member after all."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace

from nora.domain.acquaintances import SAME_PERSON
from nora.domain.lineage import ACQUAINTANCE, ROW, Lineage, LineageEntry
from nora.memory.domain.admission_proposals import (
    CreateClaim,
    CreateEntity,
    CreateIntention,
    Link,
    ProposalFields,
    RowFacts,
)
from nora.memory.domain.matters import PLAN

__all__ = ["acquaintances_in", "as_a_source", "links_two", "with_told_of"]


def acquaintances_in(lineage: Lineage) -> frozenset[str]:
    return frozenset(entry.subject for entry in lineage.entries()
                     if entry.kind == ACQUAINTANCE and entry.subject is not None)


def links_two(
    row: RowFacts, base: RowFacts | None, links: Iterable[Link], rows: Mapping[str, RowFacts],
) -> bool:
    """Whether a row that calls two the same person is about one acquaintance and one identity:
    with more of either, it would close to somebody what tells of another."""
    about = [rows[link.target] for link in links
             if link.type == "about" and link.source == row.id and link.target in rows]
    if not about and base is not None:  # It keeps what the version before was about.
        return base.parts.get("attribute") == SAME_PERSON
    return (len(about) == 2 and sum(one.pointer_kind == "identity" for one in about) == 1
            and sum(one.id in acquaintances_in(one.lineage) for one in about) == 1)


def as_a_source(data: ProposalFields, row: RowFacts) -> RowFacts:
    """`row` as one of the sources of what is written. An entity a claim or intention is about says
    here nothing of who it is: whether the new row tells of them is for `with_told_of`."""
    if row.kind != "entity" or not isinstance(data, (CreateClaim, CreateIntention)):
        return row
    return replace(row, lineage=Lineage.of({
        name: [entry for entry in entries if entry.kind != ACQUAINTANCE]
        for name, entries in row.lineage.sections}))


def with_told_of(
    data: ProposalFields, row: RowFacts, base: RowFacts | None, links: Iterable[Link],
    rows: Mapping[str, RowFacts],
) -> RowFacts:
    """`row` with an entry for each acquaintance it tells something of. A plan tells nothing of who
    is part of it, and what a row draws on or cites has brought its own entries already."""
    who: set[str] = set()
    if isinstance(data, CreateEntity) and data.person and base is None:
        who.add(row.id)
    if isinstance(data, CreateIntention) or (
            isinstance(data, CreateClaim) and data.sort != PLAN):
        about = [rows[link.target] for link in links
                 if link.type == "about" and link.source == row.id and link.target in rows]
        for entity in about:
            who |= acquaintances_in(entity.lineage)
        # A revision that names nobody keeps whom the version before was about: a plan that has
        # become the note of how it went.
        if base is not None and not about:
            who |= base.about_acquaintances
    if not who:
        return row
    told = Lineage.of({ROW: [LineageEntry(ACQUAINTANCE, one) for one in sorted(who)]})
    return replace(row, lineage=row.lineage.union(told))
