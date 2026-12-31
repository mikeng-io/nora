"""A room's own matter, changed because somebody who may speak there asked for it in their portal
room (docs/design/cognition/boundaries.md «Scope»): the change keeps the matter's scope."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from nora.domain.graph_registration import source_lineage
from nora.domain.lineage import ROW, Lineage, message
from nora.memory.domain.admission_proposals import (
    AddEdge,
    MergeEntities,
    PassContext,
    Proposal,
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
    ).plain().union(Lineage.of({ROW: (message(base.origin_room),)}))
    return (row.origin_room == base.origin_room and row.exposure == base.exposure
            and held.union(row.lineage) == held)
