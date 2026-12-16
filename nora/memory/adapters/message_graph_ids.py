"""Look up registered graph IDs for messages already selected by a pass."""

from collections.abc import Collection
from dataclasses import replace
from datetime import UTC, datetime

from nora.memory.domain.query_engine import GraphQueryEngine, GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import ReadingRoom, RetrievalUnavailableError


class SqlMessageGraphIds:
    def __init__(self, engine: GraphQueryEngine) -> None:
        self._engine = engine

    async def read(
        self,
        room: ReadingRoom,
        unit: str,
        ids: Collection[int],
    ) -> dict[int, str]:
        if not unit or not ids:
            return {}
        count = len(ids)
        budget = GraphReadBudget(count, count, 1, 1, count, 12)
        async with self._engine.open_audience(
            replace(room, expected_unit=unit),
            frozenset(),
            GraphReadTime(datetime.now(UTC)),
            budget,
        ) as read:
            result = await read.message_keys(tuple(ids))
        if result.status != "ok":
            raise RetrievalUnavailableError(result.cause or "message_anchor_bound")
        return {row.native_id: row.graph_id for row in result.values}
