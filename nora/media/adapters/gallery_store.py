"""The gallery's rows in Postgres: the readable posts of a unit, with what their small copies are.
It takes no lock, and asks who turned social reading off before it opens a connection."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.schema import MEDIA_OBJECTS, SOCIAL_ITEM
from nora.infra.sql.schema_gallery import SMALL_COPY
from nora.media.adapters.held_items import SocialOff, held_media, who_is_off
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


def _row(row: Any) -> PostMedium:
    return PostMedium(
        key=MediumKey(UUID(row.id), row.position), unit=row.unit, graph_id=row.graph_id,
        network=row.network, poster=row.person, shared_at=row.taken_at, sha256=row.sha256,
        media_type=row.media_type, size=row.size,
        small=SmallCopy(row.small_sha256, row.width, row.height) if row.state == "kept" else None,
        width=row.original_width, height=row.original_height, seconds=row.seconds,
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
    ) -> tuple[tuple[PostMedium, ...], bool]:
        which: list[sa.ColumnElement[bool]] = [
            _I.unit == unit,
            sa.or_(_M.media_type.like("image/%"), _M.media_type.like("video/%")),
        ]
        if chosen.since is not None:
            which.append(_I.taken_at >= chosen.since)
        if chosen.until is not None:
            which.append(_I.taken_at < chosen.until)
        if chosen.named is not None:
            which.append(self._names_person(_I.unit, _I.graph_id, sorted(chosen.named)))
        if after is not None:
            which.append(_I.taken_at <= after.shared_at)
        # What somebody could read of it here: the post's caption, and what Nora says it shows.
        reading = _reading()
        said = sa.func.concat_ws(
            " ", _I.caption, reading.op("->>")("title"), reading.op("->>")("description"))
        which += [said.icontains(word, autoescape=True) for word in chosen.words]
        off, unknown = await self._off(_I.unit == unit)
        m = held_media(off | unknown, *which)
        rows = self._with_copy(m).order_by(m.c.taken_at.desc(), m.c.id, m.c.position).limit(limit)
        if after is not None:
            rows = rows.where(sa.or_(
                m.c.taken_at < after.shared_at,
                sa.tuple_(m.c.id, m.c.position) > sa.tuple_(
                    sa.cast(str(after.medium.post), sa.Uuid(as_uuid=False)),
                    sa.literal(after.medium.position)),
            ))
        async with self._engine.connect() as conn:
            return tuple(_row(row) for row in await conn.execute(rows)), not unknown

    async def medium(self, key: MediumKey) -> PostMedium | None:
        ours = _I.id == str(key.post)
        off, _ = await self._off(ours)
        m = held_media(off, ours)
        reading = sa.select(_reading()).where(_M.sha256 == m.c.sha256).scalar_subquery()
        caption = sa.select(_I.caption).where(_I.id == m.c.id).scalar_subquery()
        async with self._engine.connect() as conn:
            row = (await conn.execute(self._with_copy(m).add_columns(
                caption.label("caption"), reading.label("reading"),
            ).where(m.c.position == key.position,
                    sa.or_(m.c.media_type.like("image/%"),
                           m.c.media_type.like("video/%"))))).one_or_none()
        if row is None:
            return None
        said = row.reading["description"] or row.reading["title"]
        return replace(_row(row), caption=row.caption or None, reading=said or None)
