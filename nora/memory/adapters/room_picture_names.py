"""Whom Nora recognised in the pictures of group rooms, for whoever is shown the messages."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.sightings import PictureFaces, said_beside
from nora.domain.social_consent import SocialOff, who_is_off
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, MEDIA_ITEM
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.room_pictures import looked_at, named_in_rooms
from nora.infra.sql.schema import FACE_WEIGHED
from nora.memory.domain.sightings import SIGHTING_PART


class SqlRoomPictureNames:
    def __init__(
        self, engine: AsyncEngine, name_of: Callable[[str], Awaitable[str | None]], *,
        rooms: Callable[[Collection[tuple[str, str]]], Awaitable[Collection[tuple[str, str]]]],
        social_off: SocialOff, tells: Callable[[str, str], Awaitable[bool]],
    ) -> None:
        """`rooms`: which of these may have people named in their pictures; `social_off`: who
        turned social reading off, and is named in none; `tells`: whether a chat may be told."""
        self._engine = engine
        self._name_of = name_of
        self._rooms = rooms
        self._social_off = social_off
        self._tells = tells

    async def beside(
        self, message_ids: Collection[int], *, chat: tuple[str, str] | None,
    ) -> Mapping[tuple[int, str], str]:
        """What to say in `chat` beside each picture of these messages that a room still shows, by
        message and digest. Somebody whose name cannot be told is left out."""
        if not message_ids:
            return {}
        rows, off, unread = await self._read(MEDIA_ITEM.c.message_id.in_(message_ids))
        if rows and (chat is None or not await self._tells(*chat)):
            return {(row.message_id, row.sha256): said_beside((), told=False) for row in rows
                    if row.unseen is not None or row.waits}
        names = {person: await self._name_of(person)
                 for person in {person for row in rows for person in row.identities or ()} - off}
        people: dict[tuple[int, str], set[str]] = defaultdict(set)
        waits, unseen = set(), set()
        for row in rows:
            key = (row.message_id, row.sha256)
            people[key].update(filter(None, map(names.get, row.identities or ())))
            if row.unseen or unread.intersection(row.identities or ()):
                unseen.add(key)
            elif row.unseen is None and row.waits:
                waits.add(key)
        return {key: said for key, who in people.items() if (said := said_beside(
            who, looked=key not in unseen | waits, waits=key not in unseen))}

    async def of(self, message: int, sha256: str) -> PictureFaces | None:
        """Who is in the picture `sha256` of one message; None where nobody looks for faces."""
        rows, off, unread = await self._read(
            MEDIA_ITEM.c.message_id == message, MEDIA_ITEM.c.sha256 == sha256)
        if not any(row.unseen is not None or row.waits for row in rows):
            return None
        people = {person for row in rows for person in row.identities or ()}
        return PictureFaces(tuple(sorted(people - off)), looked=not people & unread
                            and all(row.unseen is False for row in rows))

    async def _read(self, *which: Any) -> tuple[Sequence[Any], set[str], set[str]]:
        """A row per picture and name, whom to leave out of them, and whose choice was unread."""
        c, e, w = CLAIM.c, EDGE.c, FACE_WEIGHED.c
        shown = named_in_rooms(*which).subquery()
        p = shown.c
        named = EDGE.join(CLAIM, sa.and_(
            c.unit == e.unit, c.id == e.src_id, c.part == SIGHTING_PART, c.state == "live",
            c.exposure == "external", graph_visible(CLAIM)))
        async with self._engine.connect() as conn:
            unseen, waits = looked_at(p, sql_clock(conn, sa.func.now()))
            query = sa.select(
                p.message_id, p.sha256, p.platform, p.conversation_id, c.identities,
                unseen.label("unseen"), waits.label("waits"),
            ).select_from(shown.outerjoin(named, sa.and_(
                e.unit == p.unit, e.dst_id == p.graph_id, e.type == "cites",
            )).outerjoin(FACE_WEIGHED, sa.and_(w.unit == p.unit, w.graph_id == p.graph_id)))
            rows = (await conn.execute(query)).all()
        rooms = await self._rooms({(row.platform, row.conversation_id) for row in rows})
        rows = [row for row in rows if (row.platform, row.conversation_id) in rooms]
        off, unread = await who_is_off(
            self._social_off, {person for row in rows for person in row.identities or ()})
        return rows, off | unread, unread
