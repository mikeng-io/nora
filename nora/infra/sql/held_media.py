"""Which held media of the recorded posts a unit may be shown: one rule for the gallery, the small
copies and whoever says that either changed."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from nora.domain.social_stream import HIDING_STATES
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.graph_revocations import graph_visible, visible_media
from nora.infra.sql.schema import (
    BLOB_TOMBSTONE,
    MEDIA_OBJECTS,
    SOCIAL_ITEM,
    SOCIAL_ITEM_STATE,
)

_I = SOCIAL_ITEM.c


def social_item_hidden(
    network: Any, item_id: Any, *, at: datetime | None = None,
) -> sa.ColumnElement[bool]:
    """A source removal applies across the copies of one logical post."""
    st = SOCIAL_ITEM_STATE.c
    where: list[Any] = [
        st.network == network, st.item_id == item_id, st.source_state.in_(HIDING_STATES),
    ]
    if at is not None:
        where.append(sa.func.coalesce(st.occurred_at, st.recorded_at) <= at)
    return sa.exists().where(*where)


def readable(opted_out: Collection[str]) -> list[sa.ColumnElement[bool]]:
    """What a unit's copy must be for anyone there to read it."""
    return [
        _I.unit.is_not(None), _I.graph_id.is_not(None), _I.state == "live",
        graph_visible(SOCIAL_ITEM), ~social_item_hidden(_I.network, _I.item_id),
        _I.person.not_in(sorted(opted_out)),
    ]


def held_media(opted_out: Collection[str], *which: Any) -> sa.Subquery:
    """One row per held medium of each readable copy that `which` selects, in the item's own
    order."""
    media = sa.func.string_to_array(_I.media_ref, ",")
    kept = sa.func.unnest(media).table_valued(
        sa.column("sha256", sa.Text), with_ordinality="position",
    ).render_derived()
    t = BLOB_TOMBSTONE.c
    gone = sa.exists().where(t.sha256 == kept.c.sha256, t.deleted_at > _I.recorded_at)
    return sa.select(
        _I.id, _I.network, _I.item_id, _I.person, _I.taken_at, _I.unit, _I.graph_id,
        _I.recorded_at, kept.c.sha256, kept.c.position, MEDIA_OBJECTS.c.media_type,
        MEDIA_OBJECTS.c.size, sa.func.cardinality(media).label("in_post"),
    ).select_from(SOCIAL_ITEM.join(kept, sa.true()).join(
        MEDIA_OBJECTS, MEDIA_OBJECTS.c.sha256 == kept.c.sha256,
    )).where(
        *readable(opted_out), *which, ~gone, visible_media(kept.c.sha256, unit=_I.unit),
    ).subquery()


def shown_media(opted_out: Collection[str], *which: Any) -> sa.Subquery:
    """The held pictures and videos that members of each unit are shown."""
    # What memory's member rule asks of a post besides. Were one let through here and refused
    # there, a page ending on it could name no next one, and all that is older would be hidden.
    r, kind = REGISTRY.c, MEDIA_OBJECTS.c.media_type
    return held_media(
        opted_out, *which, sa.or_(kind.like("image/%"), kind.like("video/%")),
        _I.exposure == "external", _I.origin_room.is_(None),
        _I.lineage.in_([sa.literal([], JSONB), sa.literal({}, JSONB)]),
        sa.exists().where(r.unit == _I.unit, r.id == _I.graph_id, r.state != "tombstoned"),
    )
