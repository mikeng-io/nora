"""Persist reasoning-strip evidence for observation only because acting on it would change turn
behavior.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.reasoning_strip import (
    ReasoningStripObservation,
    normalise_observation,
)
from nora.infra.sql.schema import REASONING_STRIP_LOG


class SqlReasoningStripStore:
    """Satisfies `nora.domain.reasoning_strip.ReasoningStripStore`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def record_observation(
        self, observation: ReasoningStripObservation
    ) -> None:
        row = normalise_observation(observation)
        stmt = sa.insert(REASONING_STRIP_LOG).values(
            id=row.id,
            path=row.path,
            model=row.model,
            reasoning_effort=row.reasoning_effort,
            tag_id=row.tag_id,
            model_calls=row.model_calls,
            continuation_calls=row.continuation_calls,
            strip_calls=row.strip_calls,
            stripped_blocks=row.stripped_blocks,
            created_at=row.created_at,
        )
        async with self._engine.begin() as conn:
            await conn.execute(stmt)
