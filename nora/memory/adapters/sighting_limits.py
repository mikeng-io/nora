"""What a read may do with a sighting: it takes every limit of the item it cites, and is met
through that item, never by walking from the person."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.held_media import social_item_hidden
from nora.infra.sql.room_pictures import named_in_rooms
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.memory.domain.sightings import RECOGNITION, SIGHTING_PART


def sighting_revoked(unit: Any, claim: Any, part: Any) -> sa.ColumnElement[bool]:
    """A sighting whose item is gone, forgotten or removed at its source is gone with it, and one
    in a room's picture with the picture."""
    item, edge = SOCIAL_ITEM.alias("sighted_item"), EDGE.alias("sighted_in")
    sent = named_in_rooms().subquery("sighted_picture")
    return sa.and_(part == SIGHTING_PART, ~sa.exists(
        sa.select(1).select_from(edge.join(item, sa.and_(
            item.c.unit == edge.c.unit, item.c.graph_id == edge.c.dst_id,
        ))).where(
            edge.c.unit == unit, edge.c.src_id == claim, edge.c.type == "cites",
            item.c.state == "live", graph_visible(item),
            ~social_item_hidden(item.c.network, item.c.item_id),
        )
    ), ~sa.exists(sa.select(1).select_from(edge.join(sent, sa.and_(
        sent.c.unit == edge.c.unit, sent.c.graph_id == edge.c.dst_id,
    ))).where(edge.c.unit == unit, edge.c.src_id == claim, edge.c.type == "cites")))


def not_about_sighting(edge: Any) -> sa.ColumnElement[bool]:
    """Leaves out the `about` edges of sightings, which only recognition writes."""
    return sa.or_(edge.type != "about", edge.occasion.is_distinct_from(RECOGNITION))


def named_by(unit: Any, item: Any, *which: sa.ColumnElement[bool]) -> sa.ColumnElement[bool]:
    """Whether a live sighting that `which` selects names somebody in the unit's `item`."""
    c, edge = CLAIM.c, EDGE.alias("naming_cites")
    return sa.exists(sa.select(1).select_from(edge.join(CLAIM, sa.and_(
        c.unit == edge.c.unit, c.id == edge.c.src_id,
    ))).where(
        edge.c.unit == unit, edge.c.dst_id == item, edge.c.type == "cites",
        c.part == SIGHTING_PART, c.state == "live", c.exposure == "external",
        graph_visible(CLAIM), *which,
    ))


def names_person(unit: Any, item: Any, person_ids: Sequence[str]) -> sa.ColumnElement[bool]:
    """`named_by` for one person under any of their ids. It narrows a list of items, and the read
    that names people still decides each one."""
    return named_by(unit, item, CLAIM.c.identities.overlap(list(person_ids)))
