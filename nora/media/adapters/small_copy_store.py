"""The small copies in Postgres, over the posts any unit may read and what people sent in rooms,
and the clean films, over the videos of shared rooms alone."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any, Generic, TypeVar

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
from nora.infra.sql.schema import MESSAGES, SOCIAL_ITEM
from nora.infra.sql.schema_gallery import CLEAN_FILM, SMALL_COPY
from nora.infra.sql.sent_media import sent_pictures
from nora.media.domain.carried import still_carried
from nora.media.domain.clean_film import MadeFilm
from nora.media.domain.small_copies import MOST_ATTEMPTS, Leaving, MadeCopy, Original

M = TypeVar("M")
_ORIGINAL = (sa.column("sha256", sa.Text), sa.column("media_type", sa.Text),
             sa.column("size", sa.BigInteger), sa.column("taken_at", sa.DateTime(timezone=True)))
#: How long a failed original rests before it is tried again.
_REST = timedelta(hours=1)
#: How long a copy may be on its way in before its row counts as left by a process that stopped.
_BEING_WRITTEN = timedelta(hours=1)


async def _sent(
    conn: AsyncConnection, *which: sa.ColumnElement[bool],
) -> list[sa.Select[Any]]:
    """Every original that a room still shows, of the messages `which` selects."""
    edited = [row for row in await conn.execute(sent_pictures(FILES_STAY, *which, edited=True))
              if still_carried(row.platform, row.original, row.edit, held=row.held,
                               position=row.position)]
    kept = sa.values(*_ORIGINAL, name="kept").data([
        (r.sha256, r.media_type, r.size, r.taken_at) for r in edited])
    return [sent_pictures(FILES_STAY, *which, edited=False),
            *((sa.select(kept),) if edited else ())]


class _Copies(Generic[M]):
    """One kind of copy in its `table`, whose column `named` holds the hash of a copy's bytes."""

    def __init__(self, engine: AsyncEngine, *, table: sa.Table, named: str) -> None:
        self._engine = engine
        self._table = table
        self._c = table.c
        self._named = table.c[named]

    async def _posters(self) -> tuple[set[str], set[str]]:
        """The posters who are off, and those nobody can answer for now."""
        return set(), set()

    async def _shown(self, conn: AsyncConnection, off: set[str]) -> sa.Subquery:
        """Every original that is still shown, for making a copy and letting it go."""
        raise NotImplementedError

    def _described(self, made: M) -> dict[str, Any]:
        """The columns that say what a copy is."""
        raise NotImplementedError

    def _measured(self, size: tuple[int, int] | None) -> dict[str, Any]:
        """The columns that say what an original without a copy is."""
        return {}

    async def _tell(self, conn: AsyncConnection, originals: tuple[str, ...]) -> None:
        """Say that these have a copy now."""
        await tell_small_copies(conn, originals)

    def _long_ago(self, rest: timedelta) -> sa.ColumnElement[bool]:
        return self._c.tried_at < sa.func.clock_timestamp() - rest

    async def without_copy(self, *, limit: int) -> tuple[Original, ...]:
        off, unknown = await self._posters()
        before = self._table.alias()
        async with self._engine.connect() as conn:
            m = await self._shown(conn, off | unknown)
            settled = sa.exists().where(self._c.original_sha256 == m.c.sha256, ~sa.and_(
                self._c.state == "failed", self._c.attempts < MOST_ATTEMPTS, self._long_ago(_REST)))
            rows = await conn.execute(
                sa.select(m.c.sha256, m.c.media_type, m.c.size)
                .select_from(m.outerjoin(before, before.c.original_sha256 == m.c.sha256))
                .where(~settled).group_by(m.c.sha256, m.c.media_type, m.c.size)
                .order_by(sa.func.max(before.c.tried_at).nulls_first(),
                          sa.func.max(m.c.taken_at).desc(), m.c.sha256).limit(limit))
            return tuple(Original(r.sha256, r.media_type, r.size) for r in rows)

    async def begin(self, original: str, sha256: str, made: M) -> bool:
        values: dict[str, Any] = {
            "state": "going", self._named.name: sha256, **self._described(made),
            "tried_at": sa.func.clock_timestamp(),
        }
        table = self._table
        async with self._engine.begin() as conn:
            return bool((await conn.execute(
                pg_insert(table).values(original_sha256=original, **values)
                .on_conflict_do_update(index_elements=["original_sha256"], set_=values,
                                       where=self._c.state == "failed"))).rowcount)

    async def keep(self, copies: Mapping[str, str]) -> None:
        table = self._table
        async with self._engine.begin() as conn:
            kept = await conn.scalars(sa.update(table).where(
                sa.tuple_(self._c.original_sha256, self._named).in_(sorted(copies.items())),
                self._c.state == "going",
            ).values(state="kept", attempts=0).returning(self._c.original_sha256))
            if made := tuple(kept):
                await self._tell(conn, made)

    async def rest(self, original: str) -> None:
        table = self._table
        async with self._engine.begin() as conn:
            await conn.execute(pg_insert(table).values(
                original_sha256=original, state="failed", attempts=0,
            ).on_conflict_do_update(
                index_elements=["original_sha256"],
                set_={"tried_at": sa.func.clock_timestamp()}, where=self._c.state != "kept"))

    async def failed(
        self, original: str, *, for_good: bool, size: tuple[int, int] | None,
    ) -> None:
        tries = MOST_ATTEMPTS if for_good else 1
        table, measured = self._table, self._measured(size)
        async with self._engine.begin() as conn:
            await conn.execute(pg_insert(table).values(
                original_sha256=original, state="failed", attempts=tries, **measured,
            ).on_conflict_do_update(
                index_elements=["original_sha256"],
                set_={"attempts": self._c.attempts + tries, "tried_at": sa.func.clock_timestamp(),
                      **measured},
                where=self._c.state == "failed"))

    async def let_go(self) -> None:
        table = self._table
        async with self._engine.connect() as conn:
            if not await conn.scalar(sa.select(sa.exists().select_from(table))):
                return  # The common case where none are made: ask about nothing else.
        # A copy goes only when its poster is known to be off, never because nobody could say.
        off, _ = await self._posters()
        async with self._engine.begin() as conn:
            m = await self._shown(conn, off)
            # A set difference: NOT IN would compare every copy with every original.
            unread = self._c.original_sha256.in_(sa.except_(
                sa.select(table.alias().c.original_sha256), sa.select(m.c.sha256)))
            await conn.execute(sa.delete(table).where(self._c.state == "failed", unread))
            await conn.execute(sa.update(table).where(
                self._c.state == "kept", unread).values(state="going"))

    async def leaving(self, *, limit: int) -> tuple[Leaving, ...]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(self._c.original_sha256, self._named.label("copy_sha256"))
                .where(self._c.state == "going", self._long_ago(_BEING_WRITTEN))
                .order_by(self._c.tried_at, self._c.original_sha256).limit(limit))).all()
            named = await held_elsewhere(conn, [row.copy_sha256 for row in rows])
        return tuple(Leaving(row.original_sha256, row.copy_sha256, row.copy_sha256 in named)
                     for row in rows)

    async def gone(self, original: str) -> None:
        table = self._table
        async with self._engine.begin() as conn:
            await conn.execute(sa.delete(table).where(
                self._c.original_sha256 == original, self._c.state == "going"))


class SqlSmallCopies(_Copies[MadeCopy]):
    """`social_off` says who of some posters turned social reading off."""

    def __init__(self, engine: AsyncEngine, *, social_off: SocialOff) -> None:
        super().__init__(engine, table=SMALL_COPY, named="small_sha256")
        self._social_off = social_off

    async def _posters(self) -> tuple[set[str], set[str]]:
        async with self._engine.connect() as conn:
            posters = tuple(await conn.scalars(sa.select(SOCIAL_ITEM.c.person).distinct()))
        return await who_is_off(self._social_off, posters)

    async def _shown(self, conn: AsyncConnection, off: set[str]) -> sa.Subquery:
        posts = shown_media(off)
        return sa.union_all(sa.select(*(posts.c[column.name] for column in _ORIGINAL)),
                            *await _sent(conn)).subquery("shown")

    def _described(self, made: MadeCopy) -> dict[str, Any]:
        return {"width": made.width, "height": made.height, "seconds": made.seconds,
                **self._measured((made.original_width, made.original_height))}

    def _measured(self, size: tuple[int, int] | None) -> dict[str, Any]:
        width, height = size or (None, None)
        return {"original_width": width, "original_height": height}

    async def _tell(self, conn: AsyncConnection, originals: tuple[str, ...]) -> None:
        await tell_media(conn, media_changed, holds_any(text_array(originals)))
        await super()._tell(conn, originals)


class SqlCleanFilms(_Copies[MadeFilm]):
    """Only what a shared room shows has one: a direct room's holder has the original."""

    def __init__(self, engine: AsyncEngine) -> None:
        super().__init__(engine, table=CLEAN_FILM, named="film_sha256")

    async def _shown(self, conn: AsyncConnection, off: set[str]) -> sa.Subquery:
        sent = sa.union_all(
            *await _sent(conn, MESSAGES.c.conversation_type == "group")).subquery("sent")
        return sa.select(sent).where(sent.c.media_type.like("video/%")).subquery("shown")

    def _described(self, made: MadeFilm) -> dict[str, Any]:
        facts = made.facts
        return {"size": len(made.data), "width": facts.width, "height": facts.height,
                "seconds": facts.seconds, "codecs": facts.codecs}
