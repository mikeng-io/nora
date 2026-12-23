"""The gallery's rows in Postgres: the readable posts of a unit, with what their small copies are.
It takes no lock, and asks who turned social reading off before it opens a connection."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.gallery_notices import holds_any, text_array
from nora.infra.sql.held_media import shown_media
from nora.infra.sql.schema import MEDIA_OBJECTS, SOCIAL_ITEM
from nora.infra.sql.schema_gallery import SMALL_COPY
from nora.media.adapters.held_items import SocialOff, who_is_off
from nora.media.domain.gallery import (
    GalleryFilter,
    GalleryPlace,
    MediumKey,
    PostMedium,
    SmallCopy,
)

_I = SOCIAL_ITEM.c
_M = MEDIA_OBJECTS.c
_S = SMALL_COPY.c

#: Whether a live sighting names one of the ids in a unit's item: memory's own rule.
NamesPerson = Callable[[Any, Any, Sequence[str]], sa.ColumnElement[bool]]


def _reading() -> sa.ColumnElement[Any]:
    return sa.func.nora_media_reading_of(
        sa.func.to_jsonb(MEDIA_OBJECTS.table_valued()), type_=JSONB)


def _texts(m: sa.Subquery) -> tuple[sa.Label[Any], ...]:
    """The post's caption and what Nora says the medium shows, as both are stored."""
    return (
        sa.select(_I.caption).where(_I.id == m.c.id).scalar_subquery().label("caption"),
        sa.select(_reading()).where(_M.sha256 == m.c.sha256).scalar_subquery().label("reading"),
    )


def _row(row: Any) -> PostMedium:
    told = row._mapping
    reading = told.get("reading") or {}
    return PostMedium(
        key=MediumKey(UUID(row.id), row.position), unit=row.unit, graph_id=row.graph_id,
        network=row.network, poster=row.person, shared_at=row.taken_at, sha256=row.sha256,
        media_type=row.media_type, size=row.size, in_post=row.in_post,
        small=SmallCopy(row.small_sha256, row.width, row.height) if row.state == "kept" else None,
        width=row.original_width, height=row.original_height, seconds=row.seconds,
        caption=told.get("caption") or None,
        reading=reading.get("description") or reading.get("title") or None,
    )


class SqlGallery:
    def __init__(
        self, engine: AsyncEngine, *, social_off: SocialOff, names_person: NamesPerson,
    ) -> None:
        self._engine = engine
        self._social_off = social_off
        self._names_person = names_person

    async def _off(self, *which: sa.ColumnElement[bool]) -> tuple[set[str], set[str]]:
        """Which posters are off and which nobody can answer for; raises when that is all."""
        async with self._engine.connect() as conn:
            posters = set(await conn.scalars(sa.select(_I.person).distinct().where(*which)))
        off, unknown = await who_is_off(self._social_off, posters)
        if posters and unknown == posters:
            raise RuntimeError("no poster's choice could be read")
        return off, unknown

    @staticmethod
    def _with_copy(m: sa.Subquery) -> sa.Select[Any]:
        return sa.select(
            m, _S.state, _S.small_sha256, _S.width, _S.height, _S.original_width,
            _S.original_height, _S.seconds,
        ).select_from(m.outerjoin(SMALL_COPY, _S.original_sha256 == m.c.sha256))

    async def page(
        self, unit: str, chosen: GalleryFilter, *, after: GalleryPlace | None, limit: int,
        texts: bool = False,
    ) -> tuple[tuple[PostMedium, ...], bool]:
        which: list[sa.ColumnElement[bool]] = [_I.unit == unit]
        if chosen.since is not None:
            which.append(_I.taken_at >= chosen.since)
        if chosen.until is not None:
            which.append(_I.taken_at < chosen.until)
        if chosen.named is not None:
            which.append(self._names_person(_I.unit, _I.graph_id, sorted(chosen.named)))
        if after is not None:
            which.append(_I.taken_at <= after.shared_at)
        off, unknown = await self._off(_I.unit == unit)
        m = shown_media(off | unknown, *which)
        rows = self._with_copy(m).order_by(m.c.taken_at.desc(), m.c.id, m.c.position).limit(limit)
        if after is not None:
            rows = rows.where(sa.or_(
                m.c.taken_at < after.shared_at,
                sa.tuple_(m.c.id, m.c.position) > sa.tuple_(
                    sa.cast(str(after.medium.post), sa.Uuid(as_uuid=False)),
                    sa.literal(after.medium.position)),
            ))
        if texts:  # Read for the rows of the page only.
            m = rows.subquery()
            rows = sa.select(m, *_texts(m)).order_by(m.c.taken_at.desc(), m.c.id, m.c.position)
        async with self._engine.connect() as conn:
            return tuple(_row(row) for row in await conn.execute(rows)), not unknown

    async def medium(self, key: MediumKey) -> PostMedium | None:
        ours = _I.id == str(key.post)
        off, _ = await self._off(ours)
        m = shown_media(off, ours)
        async with self._engine.connect() as conn:
            row = (await conn.execute(self._with_copy(m).add_columns(*_texts(m)).where(
                m.c.position == key.position))).one_or_none()
        return None if row is None else _row(row)

    async def showing(
        self, unit: str, pictures: Collection[str],
    ) -> tuple[tuple[PostMedium, ...], bool]:
        wanted = text_array(pictures)
        ours = (_I.unit == unit, holds_any(wanted))
        off, unknown = await self._off(*ours)
        m = shown_media(off | unknown, *ours)
        async with self._engine.connect() as conn:
            rows = await conn.execute(self._with_copy(m).where(
                m.c.sha256 == sa.any_(wanted)).order_by(m.c.taken_at.desc(), m.c.id, m.c.position))
            return tuple(_row(row) for row in rows), not unknown
