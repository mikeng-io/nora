"""What a read may do with a sighting: it takes every limit of the item it cites, and is met
through that item, never by walking from the person."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.infra.sql.social_item_writes import social_item_hidden
from nora.memory.domain.sightings import RECOGNITION, SIGHTING_PART


def sighting_revoked(unit: Any, claim: Any, part: Any) -> sa.ColumnElement[bool]:
    """A sighting whose item is gone, forgotten or removed at its source is gone with it."""
    item, edge = SOCIAL_ITEM.alias("sighted_item"), EDGE.alias("sighted_in")
    return sa.and_(part == SIGHTING_PART, ~sa.exists(
        sa.select(1).select_from(edge.join(item, sa.and_(
            item.c.unit == edge.c.unit, item.c.graph_id == edge.c.dst_id,
        ))).where(
            edge.c.unit == unit, edge.c.src_id == claim, edge.c.type == "cites",
            item.c.state == "live", graph_visible(item),
            ~social_item_hidden(item.c.network, item.c.item_id),
        )
    ))


def not_about_sighting(edge: Any) -> sa.ColumnElement[bool]:
    """Leaves out the `about` edges of sightings, which only recognition writes."""
    return sa.or_(edge.type != "about", edge.occasion.is_distinct_from(RECOGNITION))


def names_person(unit: Any, item: Any, person_ids: Sequence[str]) -> sa.ColumnElement[bool]:
    """Whether a live sighting names one of `person_ids` in the unit's `item`: it narrows a list
    of items, and the read that names people still decides each one."""
    claim, edge = CLAIM.alias("naming"), EDGE.alias("naming_cites")
    return sa.exists(sa.select(1).select_from(edge.join(claim, sa.and_(
        claim.c.unit == edge.c.unit, claim.c.id == edge.c.src_id,
    ))).where(
        edge.c.unit == unit, edge.c.dst_id == item, edge.c.type == "cites",
        claim.c.part == SIGHTING_PART, claim.c.state == "live",
        claim.c.identities.overlap(list(person_ids)), graph_visible(claim),
    ))
