"""What a read may do with a sighting: it takes every limit of the item it cites, and is met
through that item, never by walking from the person."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import EDGE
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
