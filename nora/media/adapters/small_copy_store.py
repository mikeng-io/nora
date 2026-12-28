"""The small copies in Postgres, over the posts any unit may read and what people sent in rooms."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.changes import media_changed
from nora.domain.media import FILES_STAY
from nora.domain.social_consent import SocialOff, who_is_off
from nora.infra.sql.attachment_notices import tell_small_copies
from nora.infra.sql.blob_refs import held_elsewhere
from nora.infra.sql.gallery_notices import holds_any, tell_media, text_array
from nora.infra.sql.held_media import shown_media
from nora.infra.sql.item_registration import of_units_on
from nora.infra.sql.schema import MESSAGES, SOCIAL_ITEM
from nora.infra.sql.schema_gallery import SMALL_COPY
from nora.infra.sql.sent_media import sent_pictures
from nora.media.domain.carried import still_carried
from nora.media.domain.small_copies import MOST_ATTEMPTS, Leaving, MadeCopy, Original

_S = SMALL_COPY.c
_ORIGINAL = (sa.column("sha256", sa.Text), sa.column("media_type", sa.Text),
             sa.column("size", sa.BigInteger), sa.column("taken_at", sa.DateTime(timezone=True)))
#: How long a failed original rests before it is tried again.
_REST = timedelta(hours=1)
#: How long a copy may be on its way in before its row counts as left by a process that stopped.
_BEING_WRITTEN = timedelta(hours=1)


def _long_ago(rest: timedelta) -> sa.ColumnElement[bool]:
    return _S.tried_at < sa.func.clock_timestamp() - rest


class SqlSmallCopies:
    """`social_off` says who of some posters turned social reading off."""

    def __init__(self, engine: AsyncEngine, *, social_off: SocialOff) -> None:
        self._engine = engine
        self._social_off = social_off

    async def _posters(self) -> tuple[set[str], set[str]]:
        """The posters who are off, and those nobody can answer for now."""
        async with self._engine.connect() as conn:
            posters = tuple(await conn.scalars(sa.select(SOCIAL_ITEM.c.person).distinct()))
        return await who_is_off(self._social_off, posters)

    async def _shown(
        self, conn: AsyncConnection, off: set[str], *, everywhere: bool,
    ) -> sa.Subquery:
        """Every original some post or room still shows, for making a copy and letting it go."""
        # `everywhere` is for letting go: a unit that is off keeps the copies it has.
        post, sent = (() if everywhere else (of_units_on(self._engine, unit),)
                      for unit in (SOCIAL_ITEM.c.unit, MESSAGES.c.unit))
        posts = shown_media(off, *post)
        edited = [row for row in await conn.execute(
                      sent_pictures(FILES_STAY, *sent, edited=True))
                  if still_carried(row.platform, row.original, row.edit, held=row.held,
                                   position=row.position)]
        kept = sa.values(*_ORIGINAL, name="kept").data([
            (r.sha256, r.media_type, r.size, r.taken_at) for r in edited])
        parts = [sa.select(*(posts.c[column.name] for column in _ORIGINAL)),
                 sent_pictures(FILES_STAY, *sent, edited=False),
                 *((sa.select(kept),) if edited else ())]
        return sa.union_all(*parts).subquery("shown")

    async def without_copy(self, *, limit: int) -> tuple[Original, ...]:
        off, unknown = await self._posters()
        before = SMALL_COPY.alias()
        async with self._engine.connect() as conn:
            m = await self._shown(conn, off | unknown, everywhere=False)
            settled = sa.exists().where(_S.original_sha256 == m.c.sha256, ~sa.and_(
                _S.state == "failed", _S.attempts < MOST_ATTEMPTS, _long_ago(_REST)))
            rows = await conn.execute(
                sa.select(m.c.sha256, m.c.media_type, m.c.size)
                .select_from(m.outerjoin(before, before.c.original_sha256 == m.c.sha256))
                .where(~settled).group_by(m.c.sha256, m.c.media_type, m.c.size)
                .order_by(sa.func.max(before.c.tried_at).nulls_first(),
                          sa.func.max(m.c.taken_at).desc(), m.c.sha256).limit(limit))
            return tuple(Original(r.sha256, r.media_type, r.size) for r in rows)

    async def begin(self, original: str, sha256: str, made: MadeCopy) -> bool:
        values: dict[str, Any] = {
            "state": "going", "small_sha256": sha256, "width": made.width, "height": made.height,
            "original_width": made.original_width, "original_height": made.original_height,
            "seconds": made.seconds, "tried_at": sa.func.clock_timestamp(),
        }
        async with self._engine.begin() as conn:
            return bool((await conn.execute(
                pg_insert(SMALL_COPY).values(original_sha256=original, **values)
                .on_conflict_do_update(index_elements=["original_sha256"], set_=values,
                                       where=_S.state == "failed"))).rowcount)

    async def keep(self, copies: Mapping[str, str]) -> None:
        async with self._engine.begin() as conn:
            kept = await conn.scalars(sa.update(SMALL_COPY).where(
                sa.tuple_(_S.original_sha256, _S.small_sha256).in_(sorted(copies.items())),
                _S.state == "going",
            ).values(state="kept", attempts=0).returning(_S.original_sha256))
            if made := tuple(kept):
                await tell_media(conn, media_changed, holds_any(text_array(made)))
                await tell_small_copies(conn, made)

    async def rest(self, original: str) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(pg_insert(SMALL_COPY).values(
                original_sha256=original, state="failed", attempts=0,
            ).on_conflict_do_update(
                index_elements=["original_sha256"],
                set_={"tried_at": sa.func.clock_timestamp()}, where=_S.state != "kept"))

    async def failed(
        self, original: str, *, for_good: bool, size: tuple[int, int] | None,
    ) -> None:
        tries = MOST_ATTEMPTS if for_good else 1
        width, height = size or (None, None)
        async with self._engine.begin() as conn:
            await conn.execute(pg_insert(SMALL_COPY).values(
                original_sha256=original, state="failed", attempts=tries,
                original_width=width, original_height=height,
            ).on_conflict_do_update(
                index_elements=["original_sha256"],
                set_={"attempts": _S.attempts + tries, "tried_at": sa.func.clock_timestamp(),
                      "original_width": width, "original_height": height},
                where=_S.state == "failed"))

    async def let_go(self) -> None:
        async with self._engine.connect() as conn:
            if not await conn.scalar(sa.select(sa.exists().select_from(SMALL_COPY))):
                return  # The common case where none are made: ask about nothing else.
        # A copy goes only when its poster is known to be off, never because nobody could say.
        off, _ = await self._posters()
        async with self._engine.begin() as conn:
            m = await self._shown(conn, off, everywhere=True)
            # A set difference: NOT IN would compare every copy with every original.
            unread = _S.original_sha256.in_(sa.except_(
                sa.select(SMALL_COPY.alias().c.original_sha256), sa.select(m.c.sha256)))
            await conn.execute(sa.delete(SMALL_COPY).where(_S.state == "failed", unread))
            await conn.execute(sa.update(SMALL_COPY).where(
                _S.state == "kept", unread).values(state="going"))

    async def leaving(self, *, limit: int) -> tuple[Leaving, ...]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(_S.original_sha256, _S.small_sha256)
                .where(_S.state == "going", _long_ago(_BEING_WRITTEN))
                .order_by(_S.tried_at, _S.original_sha256).limit(limit))).all()
            named = await held_elsewhere(conn, [row.small_sha256 for row in rows])
        return tuple(Leaving(row.original_sha256, row.small_sha256, row.small_sha256 in named)
                     for row in rows)

    async def gone(self, original: str) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(sa.delete(SMALL_COPY).where(
                _S.original_sha256 == original, _S.state == "going"))
