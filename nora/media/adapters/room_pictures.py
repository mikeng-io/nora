"""The pictures sent in group rooms that recognition has not looked at yet."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import MEDIA_ITEM
from nora.infra.sql.room_pictures import NOT_SEEN, PARTLY, TOO_OLD, named_in_rooms
from nora.infra.sql.schema import FACE_WEIGHED, MESSAGES
from nora.media.domain.recognition import HeldItem, HeldMedium

_W, _I, _M = FACE_WEIGHED.c, MEDIA_ITEM.c, MESSAGES.c
#: Only the newest messages are searched, so that a look costs the same however many are kept.
NEWEST_MESSAGES = 5_000
#: The rest after a look that was not finished.
AGAIN_AFTER = timedelta(minutes=10)


class SqlRoomPictures:
    def __init__(
        self, engine: AsyncEngine,
        rooms: Callable[[Collection[tuple[str, str]]], Awaitable[Collection[tuple[str, str]]]],
    ) -> None:
        """`rooms`: which of these, by platform and conversation id, may have people named."""
        self._engine = engine
        self._rooms = rooms

    async def waiting(
        self, units: Mapping[str, str], *, now: datetime, limit: int,
    ) -> tuple[HeldItem, ...]:
        """The newest pictures not looked at in `units`, by what is known there now, each as an
        item of its one unit. Its poster is the picture itself: who sent it says nothing of who is
        in it."""
        done = sa.exists().where(_W.unit == _I.unit, _W.graph_id == _I.graph_id, sa.or_(
            _W.known.is_(None), _W.weighed_at > now - AGAIN_AFTER,
            sa.and_(_W.known != "", ~_W.known.startswith(PARTLY)),
            sa.tuple_(_W.unit, _W.known).in_(
                [(unit, PARTLY + known) for unit, known in units.items()])))
        since = int((now - TOO_OLD).timestamp() * 1000)
        async with self._engine.connect() as conn:
            after = (await conn.scalar(sa.select(sa.func.max(_M.id))) or 0) - NEWEST_MESSAGES
            recent = (await conn.execute(sa.select(
                _M.platform, _M.conversation_id,
            ).distinct().where(
                _M.id > after, _M.ts > since, _M.unit.in_(sorted(units)),
                _M.conversation_type == "group", _M.media_json.is_not(None)))).all()
        rooms = await self._rooms([(row.platform, row.conversation_id) for row in recent])
        if not rooms:
            return ()
        async with self._engine.connect() as conn:
            # The bounds are planned for, so that Postgres sees that few messages are asked about.
            await conn.execute(sa.text("SET LOCAL plan_cache_mode = force_custom_plan"))
            rows = (await conn.execute(named_in_rooms(
                _I.message_id > after, _M.id > after, _I.unit.in_(sorted(units)), _M.ts > since,
                sa.tuple_(_M.platform, _M.conversation_id).in_(sorted(rooms)), ~done,
            ).order_by(_I.message_id.desc(), _I.sha256).limit(limit))).all()
        once = {row.graph_id: row for row in rows}.values()
        return tuple(HeldItem(
            network=row.platform, item_id=row.graph_id, poster=row.graph_id,
            taken_at=datetime.fromtimestamp(row.ts / 1000, tz=UTC),
            media=(HeldMedium(row.sha256, row.media_type),), copies={row.unit: row.graph_id},
        ) for row in once)

    async def not_seen(self, item: HeldItem, *, again: bool) -> None:
        """Keep that nobody could look at the picture, and whether to try it `again` later."""
        await self._keep(item, "" if again else NOT_SEEN)

    async def partly_seen(self, item: HeldItem, known: str) -> None:
        """Keep that it was compared with what was `known`, but not with everybody."""
        await self._keep(item, PARTLY + known)

    async def _keep(self, item: HeldItem, known: str) -> None:
        async with self._engine.begin() as conn:
            for unit, graph_id in item.copies.items():
                row = pg_insert(FACE_WEIGHED).values(
                    unit=unit, graph_id=graph_id, known=known)
                await conn.execute(row.on_conflict_do_update(constraint="pk_face_weighed", set_={
                    "known": row.excluded.known, "weighed_at": sa.func.clock_timestamp()}))
