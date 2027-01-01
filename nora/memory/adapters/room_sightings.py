"""Which sightings a read may tell now: asked of whoever hears it, and of a picture's room and the
person, on every read, because each may have changed since the name was written."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.access import IdentityAccess
from nora.domain.social_consent import who_is_off
from nora.infra.sql.cognitive_graph_schema import EDGE, MEDIA_ITEM
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.room_pictures import looked_at, named_in_rooms
from nora.infra.sql.schema import FACE_WEIGHED, MESSAGES
from nora.memory.domain.sightings import NOT_TOLD, SIGHTING_PART

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_session import _Audience

log = logging.getLogger(__name__)

Versions = Mapping[str, tuple[Mapping[str, Any], bool]]


Chat = tuple[str, str]


class RoomSightings:
    """What one read of a unit asks of `access` about the sightings it holds; without one it reads
    for nobody, and nothing is kept back. With neither `chat` nor `unit_pass` one person reads."""

    def __init__(
        self, conn: AsyncConnection, unit: str, access: IdentityAccess | None, *,
        chat: Chat | None = None, unit_pass: bool = False,
    ) -> None:
        self._conn = conn
        self._unit = unit
        self._access = access
        self._chat = chat
        self._unit_pass = unit_pass
        self._tells: dict[Chat, bool] = {}
        #: Posts and pictures with a sighting that only a failed read keeps back.
        self.unread: set[str] = set()
        #: Those with one that is kept back because of who would hear it.
        self.not_told: set[str] = set()

    @classmethod
    def heard_by(
        cls, conn: AsyncConnection, unit: str, audience: _Audience | None,
    ) -> RoomSightings:
        """For whoever is in the audience's chat, or for a pass over the whole unit."""
        if audience is None:
            return cls(conn, unit, None)
        room = audience.reading
        return cls(conn, unit, audience.access, unit_pass=room.whole_unit,
                   chat=None if room.whole_unit else (room.platform, room.conversation_id))

    async def told_here(self) -> bool:
        """Whether whoever hears this read may be told a name from a face at all."""
        return self._chat is None or bool(await self._telling({self._chat}))

    async def _telling(self, rooms: Collection[Chat]) -> set[Chat]:
        """Which of `rooms` may be told: each is asked once in a read."""
        if self._access is None:
            return set(rooms)
        new = [room for room in rooms if room not in self._tells]
        self._tells.update(zip(new, await asyncio.gather(
            *(self._access.tells_faces(*room) for room in new)), strict=True))
        return {room for room in rooms if self._tells[room]}

    async def _hears(self, named: Collection[Chat]) -> Collection[Chat]:
        """Of the rooms of pictures, those whose names this read may tell."""
        # A pass over the unit speaks in none, but what it writes of a picture returns to its room.
        if self._unit_pass:
            return await self._telling(named)
        return named if await self.told_here() else ()

    async def untold(self, versions: Versions) -> set[str]:
        """The sightings, in posts and in rooms' pictures, that this read may not tell now."""
        people = {key: frozenset(image.get("identities") or ())
                  for key, (image, revoked) in versions.items()
                  if not revoked and image.get("part") == SIGHTING_PART}
        if self._access is None or not people:
            return set()
        e, i, m = EDGE.c, MEDIA_ITEM.c, MESSAGES.c
        cited = (await self._conn.execute(sa.select(
            e.src_id, e.dst_id, m.platform, m.conversation_id,
        ).select_from(EDGE.outerjoin(
            MEDIA_ITEM, sa.and_(i.unit == e.unit, i.graph_id == e.dst_id),
        ).outerjoin(MESSAGES, m.id == i.message_id)).where(
            e.unit == self._unit, e.type == "cites", e.src_id.in_(sorted(people))))).all()

        def seen_in(sightings: Collection[str]) -> set[str]:
            return {row.dst_id for row in cited if row.src_id in sightings}

        rows = [row for row in cited if row.platform is not None]
        rooms = {row.src_id: (row.platform, row.conversation_id) for row in rows}
        posts = set() if await self.told_here() else people.keys() - rooms.keys()
        self.not_told |= seen_in(posts)
        named = await _named(self._access, rows)
        if named is None:
            self.unread |= seen_in(rooms)
            return posts | rooms.keys()
        heard = await self._hears(named)
        self.not_told |= seen_in(
            {key for key, room in rooms.items() if room in named and room not in heard})
        told = {key for key, room in rooms.items() if room in heard}
        off, unknown = await who_is_off(
            self._access.social_off_ids, frozenset().union(*(people[key] for key in told)))
        self.unread |= seen_in(
            {key for key in told if people[key] & unknown and not people[key] & off})
        return posts | rooms.keys() - {key for key in told if not people[key] & (off | unknown)}

    async def looks(self, pictures: Collection[str]) -> dict[str, str]:
        """Of rooms' `pictures`, `waiting` for one she is still to look at, `unavailable` for one
        that was not all checked, and `NOT_TOLD` for each where who is in it may not be heard."""
        if self._access is None:
            return {}
        w = FACE_WEIGHED.c
        shown = named_in_rooms(MEDIA_ITEM.c.unit == self._unit,
                               MEDIA_ITEM.c.graph_id.in_(sorted(pictures))).subquery()
        p = shown.c
        unseen, waits = looked_at(p, sql_clock(self._conn, sa.func.now()))
        rows = (await self._conn.execute(sa.select(
            p.graph_id, p.platform, p.conversation_id, unseen.label("unseen"),
            waits.label("waits"),
        ).select_from(shown.outerjoin(
            FACE_WEIGHED, sa.and_(w.unit == p.unit, w.graph_id == p.graph_id))))).all()
        named = await _named(self._access, rows)
        if named is None:
            return {row.graph_id: "unavailable" for row in rows}
        heard = await self._hears(named)
        found = {}
        for row in rows:
            waits = row.unseen is None and row.waits
            if (room := (row.platform, row.conversation_id)) not in named:
                continue
            if room not in heard:  # Also where nobody was found: it gives away nothing.
                if waits or row.unseen is not None:
                    found[row.graph_id] = NOT_TOLD
            elif waits or row.unseen:
                found[row.graph_id] = "waiting" if waits else "unavailable"
        return found


async def _named(
    access: IdentityAccess, rows: Collection[Any],
) -> Collection[tuple[str, str]] | None:
    """Which of the rows' rooms may have people named; None where that cannot be read."""
    try:
        return await access.rooms_naming({(row.platform, row.conversation_id) for row in rows})
    except Exception as exc:  # noqa: BLE001 - it tells nobody, and the picture says so
        log.warning("who may be named in a room was not read: %s", type(exc).__name__)
        return None
