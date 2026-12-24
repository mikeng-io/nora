"""Whom Nora recognised in the pictures of group rooms, for whoever is shown the messages."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.sightings import PictureFaces, said_beside
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, MEDIA_ITEM
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.room_pictures import TOO_OLD, named_in_rooms, unseen
from nora.infra.sql.schema import FACE_WEIGHED
from nora.memory.domain.sightings import SIGHTING_PART


class SqlRoomPictureNames:
    def __init__(
        self, engine: AsyncEngine, name_of: Callable[[str], Awaitable[str | None]],
    ) -> None:
        self._engine = engine
        self._name_of = name_of

    async def beside(self, message_ids: Collection[int]) -> Mapping[tuple[int, str], str]:
        """What to say beside each picture of these messages that a room still shows, by message
        and digest. Somebody whose name cannot be told is left out."""
        if not message_ids:
            return {}
        rows = await self._read(MEDIA_ITEM.c.message_id.in_(message_ids))
        names = {person: await self._name_of(person)
                 for person in {person for row in rows for person in row.identities or ()}}
        people: dict[tuple[int, str], set[str]] = defaultdict(set)
        unseen = set()
        for row in rows:
            key = (row.message_id, row.sha256)
            people[key].update(filter(None, (names[person] for person in row.identities or ())))
            if row.unseen:
                unseen.add(key)
        return {key: said for key, who in people.items()
                if (said := said_beside(who, looked=key not in unseen))}

    async def of(self, message: int, sha256: str) -> PictureFaces | None:
        """Who is in the picture `sha256` of one message; None where nobody looks for faces."""
        rows = await self._read(
            MEDIA_ITEM.c.message_id == message, MEDIA_ITEM.c.sha256 == sha256)
        if not any(row.unseen is not None or row.waits for row in rows):
            return None
        return PictureFaces(
            tuple(sorted({person for row in rows for person in row.identities or ()})),
            looked=all(row.unseen is False for row in rows))

    async def _read(self, *which: Any) -> Sequence[Any]:
        """A row per picture and name: `unseen` is null before a look, `waits` while one comes."""
        c, e, w = CLAIM.c, EDGE.c, FACE_WEIGHED.c
        shown = named_in_rooms(*which).subquery()
        p = shown.c
        named = EDGE.join(CLAIM, sa.and_(
            c.unit == e.unit, c.id == e.src_id, c.part == SIGHTING_PART, c.state == "live",
            c.exposure == "external", graph_visible(CLAIM)))
        missed = unseen(sa.func.coalesce(w.known, "nobody"))
        query = sa.select(
            p.message_id, p.sha256, c.identities,
            sa.case((w.graph_id.is_not(None), missed)).label("unseen"),
            (sa.func.to_timestamp(p.ts / 1000.0) > sa.func.now() - TOO_OLD).label("waits"),
        ).select_from(shown.outerjoin(named, sa.and_(
            e.unit == p.unit, e.dst_id == p.graph_id, e.type == "cites",
        )).outerjoin(FACE_WEIGHED, sa.and_(w.unit == p.unit, w.graph_id == p.graph_id)))
        async with self._engine.connect() as conn:
            return (await conn.execute(query)).all()
