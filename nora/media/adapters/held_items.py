"""The social items recognition may look at, from the units' own copies, and its later looks."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.social_consent import SocialOff, known_off, who_is_off, withheld
from nora.infra.sql.held_media import held_media, readable
from nora.infra.sql.item_registration import units_on
from nora.infra.sql.schema import FACE_WEIGHED, SOCIAL_ITEM, SOCIAL_PERCEPTION
from nora.media.domain.recognition import HeldItem, HeldMedium, LookResult

_I = SOCIAL_ITEM.c
_P = SOCIAL_PERCEPTION.c
_W = FACE_WEIGHED.c
#: Reads that settled an item; a later look joins these, never one still to be tried again.
_SETTLED = ("ok", "nothing_found", "failed")
#: The most of one person's pictures a run reads, so nobody's crowd out the others'. Most pictures
#: show no face: of somebody who posts much, the newest 60 held too few occasions to learn from.
_PICTURES_PER_PERSON = 200


class SqlHeldItems:
    def __init__(
        self, engine: AsyncEngine, *, opted_out: Collection[str],
        social_off: SocialOff | None = None,
    ) -> None:
        self._engine = engine
        self._opted_out = opted_out
        self._social_off = social_off

    async def _posters(self, *which: sa.ColumnElement[bool]) -> set[str]:
        async with self._engine.connect() as conn:
            return set(await conn.scalars(sa.select(_I.person).distinct().where(*which)))

    async def _media_by(self, posters: Collection[str]) -> sa.Subquery:
        """What is held of `posters`, whole: raises when one of them cannot be asked."""
        return held_media(self._opted_out if self._social_off is None
                          else await known_off(self._social_off, posters))

    async def _media(self) -> sa.Subquery:
        return held_media(self._opted_out if self._social_off is None
                          else await withheld(self._social_off, await self._posters()))

    async def _items(self, statement: Any) -> tuple[HeldItem, ...]:
        """The statement's media rows as items, in the order each item first appears."""
        # Whoever is handed an item works on every copy it has: none of a unit that is off.
        on = units_on(self._engine)
        async with self._engine.connect() as conn:
            rows = [row for row in await conn.execute(statement) if on is None or row.unit in on]
        media: dict[tuple[str, str], dict[int, HeldMedium]] = {}
        copies: dict[tuple[str, str], dict[str, str]] = {}
        first: dict[tuple[str, str], Any] = {}
        for row in rows:
            key = (row.network, row.item_id)
            first.setdefault(key, row)
            media.setdefault(key, {})[row.position] = HeldMedium(row.sha256, row.media_type)
            copies.setdefault(key, {})[row.unit] = row.graph_id
        return tuple(HeldItem(
            network=row.network, item_id=row.item_id, poster=row.person, taken_at=row.taken_at,
            media=tuple(medium for _, medium in sorted(media[key].items())), copies=copies[key],
        ) for key, row in first.items())

    async def item(self, network: str, item_id: str) -> HeldItem | None:
        m = await self._media_by(await self._posters(
            _I.network == network, _I.item_id == item_id))
        found = await self._items(sa.select(m).where(
            m.c.network == network, m.c.item_id == item_id).order_by(m.c.unit, m.c.position))
        return found[0] if found else None

    async def posters(self, unit: str) -> frozenset[str]:
        async with self._engine.connect() as conn:
            return frozenset(filter(None, await conn.scalars(
                sa.select(_I.person).distinct().where(_I.unit == unit))))

    async def pictures(
        self, unit: str, posters: Collection[str], *, limit: int,
    ) -> tuple[HeldItem, ...]:
        m = await self._media_by(posters)
        turn = sa.func.row_number().over(
            partition_by=m.c.person,
            order_by=(m.c.taken_at.desc(), m.c.item_id, m.c.position),
        ).label("turn")
        ranked = sa.select(m, turn).where(
            m.c.unit == unit, m.c.person.in_(sorted(posters)),
            m.c.media_type.like("image/%")).subquery()
        return await self._items(sa.select(ranked).where(
            ranked.c.turn <= _PICTURES_PER_PERSON,
        ).order_by(ranked.c.turn, ranked.c.taken_at.desc(), ranked.c.item_id).limit(limit))

    def _waiting(self, m: sa.Subquery, unit: str, known: str) -> sa.ColumnElement[bool]:
        return sa.and_(m.c.unit == unit, ~sa.exists().where(
            _W.unit == m.c.unit, _W.graph_id == m.c.graph_id,
            sa.or_(_W.known.is_(None), _W.known == known)))

    async def waiting(self, unit: str, known: str, *, limit: int) -> tuple[HeldItem, ...]:
        m = await self._media()
        last = sa.select(_W.weighed_at).where(
            _W.unit == m.c.unit, _W.graph_id == m.c.graph_id).scalar_subquery()
        return await self._newest(
            m, self._waiting(m, unit, known), limit=limit, last=sa.func.max(last))

    async def count_waiting(self, unit: str, known: str) -> int:
        m = await self._media()
        async with self._engine.connect() as conn:
            return int(await conn.scalar(sa.select(
                sa.func.count(m.c.graph_id.distinct())).where(
                self._waiting(m, unit, known))) or 0)

    async def weighed(self, unit: str, graph_id: str, known: str | None) -> None:
        row = pg_insert(FACE_WEIGHED).values(unit=unit, graph_id=graph_id, known=known)
        async with self._engine.begin() as conn:
            await conn.execute(row.on_conflict_do_update(constraint="pk_face_weighed", set_={
                "known": row.excluded.known, "weighed_at": sa.func.clock_timestamp()}))

    async def unlooked(
        self, units: Collection[str], *, limit: int, without: Collection[str],
    ) -> tuple[HeldItem, ...]:
        m = await self._media()
        latest = sa.select(_P.outcome, _P.faces).where(
            _P.network == m.c.network, _P.item_id == m.c.item_id,
        ).order_by(_P.recorded_at.desc(), _P.id.desc()).limit(1).correlate(m).lateral()
        waiting = sa.exists(sa.select(1).select_from(latest).where(
            latest.c.faces == "unavailable", latest.c.outcome.in_(_SETTLED)))
        occasion = m.c.network + ":" + m.c.item_id
        return await self._newest(m, sa.and_(
            waiting, m.c.unit.in_(units), occasion.not_in(sorted(without))), limit=limit)

    async def _newest(
        self, m: sa.Subquery, which: sa.ColumnElement[bool], *, limit: int,
        last: sa.ColumnElement[Any] | None = None,
    ) -> tuple[HeldItem, ...]:
        """The items `which` selects: without a `last` first, then by oldest `last`, then newest."""
        turn = sa.func.row_number().over(order_by=(
            *(() if last is None else (last.asc().nulls_first(),)),
            sa.func.max(m.c.taken_at).desc(), m.c.item_id)).label("turn")
        chosen = sa.select(m.c.network, m.c.item_id, turn).where(which).group_by(
            m.c.network, m.c.item_id).order_by(turn).limit(limit).subquery()
        return await self._items(sa.select(m).join(chosen, sa.and_(
            chosen.c.network == m.c.network, chosen.c.item_id == m.c.item_id,
        )).order_by(chosen.c.turn, m.c.unit, m.c.position))

    async def record_look(self, item: HeldItem, result: LookResult) -> None:
        """Append the settled perception again with this look, unless it already says so. It is
        counted against no unit's day: no model was called."""
        latest = sa.select(SOCIAL_PERCEPTION).where(
            _P.network == item.network, _P.item_id == item.item_id,
        ).order_by(_P.recorded_at.desc(), _P.id.desc()).limit(1).subquery().c
        kept = ("network", "item_id", "person", "origin", "outcome", "reason")
        async with self._engine.begin() as conn:
            await conn.execute(sa.insert(SOCIAL_PERCEPTION).from_select(
                [*kept, "units", "calls", "at", "faces"],
                sa.select(
                    *(latest[name] for name in kept), sa.literal([], latest.units.type),
                    sa.literal(0), sa.func.now(),
                    sa.literal(result, sa.Text),
                ).where(latest.outcome.in_(_SETTLED), latest.faces.is_distinct_from(result)),
            ))

    async def new_since(self, unit: str, since: datetime | None) -> int:
        async with self._engine.connect() as conn:
            return int(await conn.scalar(sa.select(sa.func.count()).select_from(
                SOCIAL_ITEM,
            ).where(_I.unit == unit, *(() if since is None else (_I.recorded_at > since,)))) or 0)

    async def withdrawn(self, unit: str, occasions: Collection[str]) -> frozenset[str]:
        occasion = _I.network + ":" + _I.item_id
        off = self._opted_out
        if self._social_off is not None:  # What is withdrawn is forgotten: only a known no counts.
            off, _ = await who_is_off(self._social_off, await self._posters())
        async with self._engine.connect() as conn:
            return frozenset(await conn.scalars(sa.select(occasion).where(
                _I.unit == unit, occasion.in_(sorted(occasions)),
                ~sa.and_(*readable(off)))))

    async def units(self) -> tuple[str, ...]:
        async with self._engine.connect() as conn:
            return tuple(sorted(filter(None, await conn.scalars(
                sa.select(_I.unit).distinct().where(_I.unit.is_not(None))))))

    async def current_units(self) -> tuple[str, ...]:
        on = units_on(self._engine)
        return tuple(unit for unit in await self.units() if on is None or unit in on)
