"""Which sightings in rooms' pictures a read may tell now: asked of the room and of the person on
every read, because either may have changed since the name was written."""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.access import IdentityAccess
from nora.domain.social_consent import who_is_off
from nora.infra.sql.cognitive_graph_schema import EDGE, MEDIA_ITEM
from nora.infra.sql.room_pictures import looked_at, named_in_rooms
from nora.infra.sql.schema import FACE_WEIGHED, MESSAGES
from nora.memory.domain.sightings import SIGHTING_PART

log = logging.getLogger(__name__)

Versions = Mapping[str, tuple[Mapping[str, Any], bool]]


class RoomSightings:
    """What one read of a unit asks of `access` about its rooms' pictures; without one it reads for
    nobody, and nothing is kept back."""

    def __init__(self, conn: AsyncConnection, unit: str, access: IdentityAccess | None) -> None:
        self._conn = conn
        self._unit = unit
        self._access = access
        #: Sightings that only a failed read keeps back.
        self.unread: set[str] = set()

    async def untold(self, versions: Versions) -> set[str]:
        """The sightings in rooms' pictures that this read may not tell now."""
        people = {key: frozenset(image.get("identities") or ())
                  for key, (image, revoked) in versions.items()
                  if not revoked and image.get("part") == SIGHTING_PART}
        if self._access is None or not people:
            return set()
        e, i, m = EDGE.c, MEDIA_ITEM.c, MESSAGES.c
        rows = (await self._conn.execute(sa.select(
            e.src_id, m.platform, m.conversation_id,
        ).select_from(EDGE.join(
            MEDIA_ITEM, sa.and_(i.unit == e.unit, i.graph_id == e.dst_id),
        ).join(MESSAGES, m.id == i.message_id)).where(
            e.unit == self._unit, e.type == "cites", e.src_id.in_(sorted(people))))).all()
        named = await _named(self._access, rows)
        if named is None:
            self.unread |= {row.src_id for row in rows}
            return {row.src_id for row in rows}
        told = {row.src_id for row in rows if (row.platform, row.conversation_id) in named}
        off, unknown = await who_is_off(
            self._access.social_off_ids, frozenset().union(*(people[key] for key in told)))
        self.unread |= {key for key in told if people[key] & unknown and not people[key] & off}
        return {row.src_id for row in rows} - {
            key for key in told if not people[key] & (off | unknown)}

    async def looks(self, pictures: Collection[str]) -> dict[str, str]:
        """Of rooms' `pictures`, `waiting` for one she is still to look at, and `unavailable` for
        one that was not all checked."""
        if self._access is None:
            return {}
        w = FACE_WEIGHED.c
        shown = named_in_rooms(MEDIA_ITEM.c.unit == self._unit,
                               MEDIA_ITEM.c.graph_id.in_(sorted(pictures))).subquery()
        p = shown.c
        unseen, waits = looked_at(p)
        rows = (await self._conn.execute(sa.select(
            p.graph_id, p.platform, p.conversation_id, unseen.label("unseen"),
            waits.label("waits"),
        ).select_from(shown.outerjoin(
            FACE_WEIGHED, sa.and_(w.unit == p.unit, w.graph_id == p.graph_id))))).all()
        named = await _named(self._access, rows)
        if named is None:
            return {row.graph_id: "unavailable" for row in rows}
        return {row.graph_id: "unavailable" if row.unseen else "waiting" for row in rows
                if (row.platform, row.conversation_id) in named
                and (row.unseen or (row.unseen is None and row.waits))}


async def _named(
    access: IdentityAccess, rows: Collection[Any],
) -> Collection[tuple[str, str]] | None:
    """Which of the rows' rooms may have people named; None where that cannot be read."""
    try:
        return await access.rooms_naming({(row.platform, row.conversation_id) for row in rows})
    except Exception as exc:  # noqa: BLE001 - it tells nobody, and the picture says so
        log.warning("who may be named in a room was not read: %s", type(exc).__name__)
        return None
