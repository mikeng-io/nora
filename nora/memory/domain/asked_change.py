"""What rests on somebody asking for it in their portal room: a change of another room's matter,
which keeps the matter's scope (docs/design/cognition/boundaries.md «Scope»), and a delivery there
at a later time (docs/design/identity/direct-messages.md «When Nora writes first»)."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import replace

from nora.domain.graph_registration import source_lineage
from nora.domain.identity import room_handle
from nora.domain.lineage import PORTAL, ROW, Lineage, message, split_room
from nora.domain.rollup import room_key
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import (
    AddEdge,
    Condition,
    MergeEntities,
    PassContext,
    Proposal,
    ProposalFields,
    Retire,
    Revise,
    RowFacts,
)


def changed_row(proposal: Proposal) -> str:
    """The row that `proposal` replaces, merges or adds a link to, or an empty string."""
    if isinstance(proposal, (Revise, Retire)):
        return proposal.base
    return proposal.source if isinstance(proposal, (AddEdge, MergeEntities)) else ""


def from_elsewhere(row: RowFacts | None, context: PassContext) -> bool:
    """Whether a portal pass reaches for a row that is not of its own room."""
    return (context.portal_room is not None and row is not None
            and row.origin_room != context.portal_room)


def as_said_there(
    base: RowFacts, context: PassContext, rows: Mapping[str, RowFacts],
) -> tuple[PassContext, dict[str, RowFacts]]:
    """The pass and its rows with the request placed in the matter's room, to decide scope by.
    A request may take several messages of the asker. Any other row of the portal room keeps its
    own, so citing one still refuses the change."""
    asked = rows[context.asked or ""]
    placed = {
        key: replace(row, origin_room=base.origin_room, room_is_dm=False,
                     exposure=base.exposure, lineage=base.lineage)
        for key, row in rows.items()
        if row.table == asked.table and row.author == asked.author
        and row.origin_room == asked.origin_room
    }
    return replace(context, room=base.origin_room, room_is_dm=False), {**rows, **placed}


def keeps_scope(row: RowFacts, base: RowFacts) -> bool:
    """Whether the changed row shows exactly where the matter did."""
    if base.origin_room is None:
        return False
    held = source_lineage(
        base.kind, origin=base.origin_room, lineage=base.lineage, is_dm=base.room_is_dm,
        unit_pass=False,
        subject=base.identities[0] if len(base.identities) == 1 else None,
        has_place_tag=base.has_place_tag,
    ).union(Lineage.of({ROW: (message(base.origin_room),)}))
    return (row.origin_room == base.origin_room and row.exposure == base.exposure
            and held.union(row.lineage) == held)


def _rooms_in(value: object) -> Iterator[str]:
    """The handle of every room `value` names, by its handle or as a condition holds it."""
    if isinstance(value, str):
        yield from re.findall(r"\broom:[0-9a-f]{12}\b", value)
    elif isinstance(value, Condition):
        yield from _rooms_in(value.value)
    elif isinstance(value, Mapping):
        if isinstance(value.get("platform"), str) and isinstance(value.get("room"), str):
            yield room_handle(room_key(value["platform"], value["room"]))
        else:
            yield from _rooms_in(tuple(value.values()))
    elif isinstance(value, (tuple, list)):
        for inner in value:
            yield from _rooms_in(inner)


def names_another_chat(
    data: ProposalFields, base: RowFacts | None, context: PassContext,
) -> Refusal | None:
    """A message planned in a portal room comes there alone, so a plan that names another chat
    would promise what never happens. A matter of another room, changed from here, stays there."""
    here = context.portal_room
    if (here is None or context.occasion != "called" or from_elsewhere(base, context)
            or getattr(data, "delivery_mode", None) != "choose_moment"):
        return None
    for field in ("rooms", "content", "condition", "drop_when"):
        if any(room != room_handle(here) for room in _rooms_in(getattr(data, field))):
            return Refusal("names_another_chat", field)
    return None


def unasked_in_private(
    data: ProposalFields, base: RowFacts | None, context: PassContext, destination: str,
) -> Refusal | None:
    """Nora writes first in a private chat only for what its person asks of her there: the pass
    that answers them cites that message. The pass that delivers it may only move it on."""
    if split_room(destination)[0] != PORTAL:
        return None
    if context.occasion == "called" and context.room == destination:
        cited = context.asked is not None and context.asked in data.citations
        return None if cited else Refusal("missing_evidence", "citations")
    if (context.occasion == "proactive" and base is not None
            and base.delivery_mode == "choose_moment" and base.origin_room == destination):
        return None
    return Refusal("not_asked_here", "delivery")
