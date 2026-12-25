"""The features of the web app that are switched under Manage: every change of one, by name, with
who made it and when. How a feature stands is its newest change; one never changed is off."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.metadata import METADATA

__all__ = ["FEATURES", "FEATURE_CHANGE", "FeatureChange", "FeatureName", "SqlFeatures"]

#: A new feature adds its name here. The table takes any, so it needs no migration.
FeatureName = Literal["gallery"]
FEATURES: tuple[FeatureName, ...] = get_args(FeatureName)

FEATURE_CHANGE = sa.Table(
    "feature_change",
    METADATA,
    sa.Column("number", sa.BigInteger, sa.Identity(), primary_key=True),
    sa.Column("id", pg.UUID(as_uuid=True), nullable=False),
    sa.Column("person_id", sa.Text, nullable=False),
    sa.Column("feature", sa.Text, nullable=False),
    sa.Column("turned_on", sa.Boolean, nullable=False),
    sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.text("clock_timestamp()")),
    sa.UniqueConstraint("person_id", "id", name="feature_change_person_id_id_key"),
)


@dataclass(frozen=True)
class FeatureChange:
    """One change. `id` is the operation's, minted by whoever made it."""

    id: uuid.UUID
    person_id: str
    feature: FeatureName
    turned_on: bool
    changed_at: datetime


_C = FEATURE_CHANGE.c
_READ = (_C.id, _C.person_id, _C.feature, _C.turned_on, _C.changed_at)


class SqlFeatures:
    """The `feature_change` table. A failed read or write raises."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def change_feature(
        self, id_: uuid.UUID, *, person_id: str, feature: FeatureName, turned_on: bool,
    ) -> FeatureChange:
        """Record it once and give back what stands under this person's id, which is another
        change where the id was used for one."""
        async with self._engine.begin() as conn:
            await conn.execute(pg_insert(FEATURE_CHANGE).values(
                id=id_, person_id=person_id, feature=feature, turned_on=turned_on,
            ).on_conflict_do_nothing(index_elements=[_C.person_id, _C.id]))
            row = (await conn.execute(sa.select(*_READ).where(
                _C.id == id_, _C.person_id == person_id))).one()
        return FeatureChange(*row)

    async def feature_change(self, id_: uuid.UUID, *, person_id: str) -> FeatureChange | None:
        """One of this person's own changes."""
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(*_READ).where(
                _C.id == id_, _C.person_id == person_id,
                _C.feature.in_(FEATURES)))).one_or_none()
        return None if row is None else FeatureChange(*row)

    async def newest_changes(self) -> dict[FeatureName, FeatureChange]:
        """The last change of each feature that was ever switched."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                sa.select(*_READ).ext(pg.distinct_on(_C.feature))
                .where(_C.feature.in_(FEATURES)).order_by(_C.feature, _C.number.desc()))
            return {row.feature: FeatureChange(*row) for row in rows}
