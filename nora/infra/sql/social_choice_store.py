"""The social stream's store where each person's choice about being read is held elsewhere: it is
asked before every read. A read that did not ask raises, so none can leave somebody in unasked."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.live import LiveSet
from nora.domain.rollup import SocialInput
from nora.domain.social_consent import SocialOff, withheld
from nora.domain.social_stream import RecordedItem
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.infra.sql.social_stream import (
    SettledRead,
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

    async def _asked(self, among: Collection[str] | None = None) -> SqlSocialStreamStore:
        """The store for one read, without who may not be read of `among`, or of all posters."""
        if among is None:
            async with self._engine.connect() as conn:
                among = set(await conn.scalars(sa.select(SOCIAL_ITEM.c.person).distinct()))
        off = await withheld(self._social_off, among)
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

    async def settled_reads(
        self, *, require_perceived: bool, units: Mapping[str, tuple[str, ...]], since: datetime,
    ) -> list[SettledRead]:
        store = await self._asked(units)
        return await store.settled_reads(
            require_perceived=require_perceived, units=units, since=since)

    async def items_of(
        self, *, persons: Sequence[str], start: datetime, end: datetime, limit: int,
    ) -> list[RecordedItem]:
        store = await self._asked(persons)
        return await store.items_of(persons=persons, start=start, end=end, limit=limit)

    async def record_perception(self, *, outcome: Any, **attempt: Any) -> None:
        """A first successful reading raises the item, so only that one asks."""
        if outcome != "ok":
            return await super().record_perception(outcome=outcome, **attempt)
        return await (await self._asked()).record_perception(outcome=outcome, **attempt)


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
