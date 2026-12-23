"""The month's sum of model costs. One statement both checks and adds, so two processes cannot
pass the limit together.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.metadata import METADATA

_HERE = sa.func.current_database()

# Keyed by the database's name too: a database copied for an evaluation has another name, so it
# neither adds to its source's sum nor is refused by it.
MODEL_SPENDING = sa.Table(
    "model_spending",
    METADATA,
    sa.Column("database_name", sa.Text, nullable=False),
    sa.Column("month", sa.Date, nullable=False),
    sa.Column("usd", sa.Numeric, nullable=False),
    sa.PrimaryKeyConstraint("database_name", "month", name="pk_model_spending"),
    sa.CheckConstraint("usd >= 0", name="ck_model_spending_usd"),
)
_S = MODEL_SPENDING.c


class SqlModelSpending:
    """Satisfies `nora.domain.model_spending.SpendingCount`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def hold_cost(
        self, month: date, usd: Decimal, *, within: Decimal,
    ) -> tuple[bool, Decimal]:
        first = insert(MODEL_SPENDING).values(database_name=_HERE, month=month, usd=usd)
        added = _S.usd + first.excluded.usd
        async with self._engine.begin() as conn:
            # The month's first row has no sum for the statement to compare.
            total: Decimal | None = None if usd > within else await conn.scalar(
                first.on_conflict_do_update(
                    index_elements=[_S.database_name, _S.month],
                    set_={"usd": added}, where=added <= within,
                ).returning(_S.usd))
            if total is not None:
                return True, total
            counted: Decimal | None = await conn.scalar(sa.select(_S.usd).where(
                _S.database_name == _HERE, _S.month == month))
        return False, counted or Decimal(0)

    async def settle_cost(self, month: date, *, held: Decimal, usd: Decimal) -> Decimal | None:
        async with self._engine.begin() as conn:
            total: Decimal | None = await conn.scalar(
                sa.update(MODEL_SPENDING)
                .where(_S.database_name == _HERE, _S.month == month)
                .values(usd=_S.usd - held + usd).returning(_S.usd))
        return total
