"""The social stream's store where each person's choice about being read is held elsewhere: it is
asked before every read. A read that did not ask raises, so none can leave somebody in unasked."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.live import LiveSet
from nora.domain.rollup_unit import SocialInput
from nora.domain.social_consent import SocialOff, known_off, withheld
from nora.domain.social_stream import RecordedItem, has_read
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.infra.sql.social_stream import (
    SqlSocialStreamStore,
    Unperceived,
    readable_social_store,
)


def _unasked() -> frozenset[str]:
    raise RuntimeError("this read never asked who turned social reading off")


class SqlSocialChoiceStore(SqlSocialStreamStore):
    def __init__(
        self, engine: AsyncEngine, *, social_off: SocialOff, metrics: Any = None,
        registration: SqlItemRegistration | None = None,
    ) -> None:
        super().__init__(
            engine, opted_out=LiveSet(_unasked), metrics=metrics, registration=registration)
        self._social_off = social_off

    async def _posters(self, *which: sa.ColumnElement[bool]) -> set[str]:
        async with self._engine.connect() as conn:
            return set(await conn.scalars(sa.select(SOCIAL_ITEM.c.person).distinct().where(*which)))

    async def _off_item(self, network: str, item_id: str) -> frozenset[str]:
        """Who of an item's posters is off; raises when one of them cannot be asked."""
        return await known_off(self._social_off, await self._posters(
            SOCIAL_ITEM.c.network == network, SOCIAL_ITEM.c.item_id == item_id))

    async def _asked(self, among: Collection[str] | None = None) -> SqlSocialStreamStore:
        """The store for one read, without who may not be read of `among`, or of all posters."""
        return self._without(await withheld(
            self._social_off, await self._posters() if among is None else among))

    def _without(self, off: frozenset[str]) -> SqlSocialStreamStore:
        return readable_social_store(
            self._engine, SimpleNamespace(social_off_ids=lambda: off),
            metrics=self._metrics, registration=self._registration)

    async def posted(
        self, *, persons: Collection[str], through_ms: int, network: str | None = None,
    ) -> SocialInput:
        store = await self._asked(persons)
        return await store.posted(persons=persons, through_ms=through_ms, network=network)

    async def social_activity(self, *, person: str, **asked: Any) -> bool:
        return await (await self._asked((person,))).social_activity(person=person, **asked)

    async def unperceived(self, *, since: datetime, limit: int) -> list[Unperceived]:
        return await (await self._asked()).unperceived(since=since, limit=limit)

    async def without_file(self, *, network: str, item_ids: Sequence[str]) -> frozenset[str]:
        store = await self._asked(await self._posters(
            SOCIAL_ITEM.c.network == network, SOCIAL_ITEM.c.item_id.in_(item_ids)))
        return await store.without_file(network=network, item_ids=item_ids)

    async def still_readable(self, *, network: str, item_id: str, person: str) -> bool:
        return not await self._off_item(network, item_id)

    async def items_of(
        self, *, unit: str, persons: Sequence[str], start: datetime, end: datetime, limit: int,
    ) -> list[RecordedItem]:
        store = await self._asked(persons)
        return await store.items_of(
            unit=unit, persons=persons, start=start, end=end, limit=limit)

    async def record_perception(
        self, *, network: str, item_id: str, outcome: Any, **attempt: Any,
    ) -> None:
        """A first successful reading raises the item, once: when nobody can say whether it may,
        nothing is recorded and the item is read again."""
        off = await self._off_item(network, item_id) \
            if has_read(outcome, attempt.get("reason")) else frozenset()
        await self._without(off).record_perception(
            network=network, item_id=item_id, outcome=outcome, **attempt)


def social_store(
    engine: AsyncEngine, persons: Any, social_off: SocialOff | None, *, metrics: Any = None,
    registration: SqlItemRegistration | None = None,
) -> SqlSocialStreamStore:
    """The one store every reader is given: `social_off` is what to ask, None where `persons`
    already holds who is off."""
    if social_off is None:
        return readable_social_store(
            engine, persons, metrics=metrics, registration=registration)
    return SqlSocialChoiceStore(
        engine, social_off=social_off, metrics=metrics, registration=registration)
