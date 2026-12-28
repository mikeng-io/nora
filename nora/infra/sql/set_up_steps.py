"""What the record says of the steps from nothing to her first answer: which were put aside, by the
journal, and whether she ever said anything. No step is stored as done."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.managed import OperationJournalState, OperationRecord
from nora.infra.sql.managed_operations import record_once
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.schema_managed import MANAGED_OPERATION
from nora.infra.sql.schema_usage import MODEL_CALL

PUT_ASIDE, TAKE_UP = "put_aside_step", "take_up_step"
_O = MANAGED_OPERATION.c
_STEP = _O.snapshot["step"].astext


@dataclass(frozen=True)
class StepChange:
    """One step put aside, or taken up again."""

    step: str
    aside: bool
    at: datetime


class SqlSetUpSteps:
    """Every read and write raises when the database cannot be reached."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def put_aside(self) -> frozenset[str]:
        """The steps whose newest change put them aside."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                sa.select(_STEP.label("step"), _O.kind).ext(pg.distinct_on(_STEP))
                .where(_O.kind.in_((PUT_ASIDE, TAKE_UP)))
                .order_by(_STEP, _O.created_at.desc(), _O.operation_id.desc()))
            return frozenset(row.step for row in rows if row.kind == PUT_ASIDE)

    async def change_step(
        self, operation_id: str, *, actor: str, step: str, aside: bool,
    ) -> StepChange:
        """Record it once and give back what stands. Its id with another change raises
        `OperationConflictError`."""
        async with self._engine.begin() as conn:
            await record_once(conn, OperationRecord(
                operation_id, PUT_ASIDE if aside else TAKE_UP, OperationJournalState.COMPLETE,
                MappingProxyType({}), snapshot=MappingProxyType({"step": step}), actor=actor))
            at = (await conn.execute(
                sa.select(_O.created_at).where(_O.operation_id == operation_id))).scalar_one()
        return StepChange(step, aside, at)

    async def step_change(self, operation_id: str) -> StepChange | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(_STEP.label("step"), _O.kind, _O.created_at).where(
                _O.operation_id == operation_id,
                _O.kind.in_((PUT_ASIDE, TAKE_UP))))).one_or_none()
        return None if row is None else StepChange(row.step, row.kind == PUT_ASIDE, row.created_at)

    async def model_answered(self, model: str) -> bool:
        """Whether the last call of this model to check what she learns brought an answer."""
        last = (sa.select(MODEL_CALL.c.outcome)
                .where(MODEL_CALL.c.model == model, MODEL_CALL.c.job.in_(("checking", "reviewing")))
                .order_by(MODEL_CALL.c.at.desc(), MODEL_CALL.c.id.desc()).limit(1))
        async with self._engine.connect() as conn:
            return await conn.scalar(last) == "ok"

    async def she_spoke(self) -> bool:
        """Whether anything she said to anybody is on record."""
        said = sa.select(MESSAGES.c.id).where(MESSAGES.c.is_nora == 1)
        async with self._engine.connect() as conn:
            return bool(await conn.scalar(sa.select(said.exists())))
