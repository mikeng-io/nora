"""The one insert into the operation journal, for a caller's own transaction."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.managed import OperationConflictError, OperationRecord
from nora.infra.sql.schema_managed import MANAGED_OPERATION


async def is_recorded(engine: AsyncEngine, operation_id: str) -> bool:
    """Whether the journal holds the operation, whatever became of it."""
    async with engine.connect() as conn:
        return bool(await conn.scalar(sa.select(sa.exists().where(
            MANAGED_OPERATION.c.operation_id == operation_id))))


async def record_once(conn: AsyncConnection, record: OperationRecord) -> bool:
    """Journal an operation: True when it is new, False when the same one stands there already.
    Its id with another effect raises `OperationConflictError`."""
    result = await conn.execute(
        pg_insert(MANAGED_OPERATION)
        .values(
            operation_id=record.operation_id,
            kind=record.kind,
            state=record.state.value,
            steps=dict(record.steps),
            snapshot=dict(record.snapshot),
            outcome=record.outcome,
            detail=record.detail,
            actor=record.actor,
        )
        .on_conflict_do_nothing(index_elements=["operation_id"])
    )
    if result.rowcount:
        return True
    existing = (await conn.execute(
        sa.select(MANAGED_OPERATION.c.kind, MANAGED_OPERATION.c.snapshot).where(
            MANAGED_OPERATION.c.operation_id == record.operation_id)
    )).one_or_none()
    if existing is not None and (
        existing.kind == record.kind and dict(existing.snapshot) == dict(record.snapshot)
    ):
        return False
    raise OperationConflictError(
        f"operation {record.operation_id!r} was recorded with a different effect")
