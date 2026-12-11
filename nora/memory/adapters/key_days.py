"""The reflection key's days: each active day's inputs, read as the replay reads them at its end.

One definition of what is observable at a day's end: the replay's own coverage picks the rows
and the wake's retrieval renders them, so a row after the day, a revoked row or a reading not yet
available is absent exactly as it is to a wake. The ids are the graph ids a claim cites.
"""

from datetime import datetime, time, timedelta
from itertools import batched
from typing import Any

from nora.memory.adapters.graph_row_render import render_graph_content
from nora.memory.adapters.replay_receipts import SqlReplayReceipts
from nora.memory.app.retrieval import RetrievalService
from nora.memory.domain.retrieval import (
    ReadingRoom,
    RetrievalAnchors,
    RetrievalBounds,
    RetrievalUnavailableError,
)

_CHUNK = 80


class SqlKeyDays:
    def __init__(self, replay: SqlReplayReceipts, retrieval: RetrievalService) -> None:
        self._replay = replay
        self._retrieval = retrieval

    async def days(
        self, unit: str, room: str, since: datetime, until: datetime,
    ) -> list[dict[str, Any]]:
        """Each day of `since..until` (in `since`'s offset) that holds an input in `room`."""
        platform, conversation = room.split(":", 1)
        reading = ReadingRoom(platform, conversation)
        days: list[dict[str, Any]] = []
        start = since
        while start < until:
            midnight = datetime.combine(
                start.date() + timedelta(days=1), time(), tzinfo=start.tzinfo)
            ends = min(midnight - timedelta(microseconds=1), until)
            coverage = await self._replay.coverage(unit, ends, since=start, room=room)
            if coverage.unavailable_inputs:
                raise RetrievalUnavailableError(
                    f"unavailable_inputs on {start.date()}: {coverage.unavailable_inputs}")
            items = sorted((item for item, _ in coverage.pending),
                           key=lambda item: (item.clock, item.graph_id))
            if items:
                rows = await self._rows(reading, [i.graph_id for i in items], start, ends)
                days.append({"day": str(start.date()), "ends_at": ends.isoformat(), "rows": [{
                    "id": item.graph_id, "at": item.clock.isoformat(),
                    "text": rows[item.graph_id]["text"], "persons": rows[item.graph_id]["persons"],
                    "media": item.source == "media_item"} for item in items]})
            start = midnight
        return days

    async def _rows(
        self, reading: ReadingRoom, ids: list[str], start: datetime, ends: datetime,
    ) -> dict[str, dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {}
        for chunk in batched(ids, _CHUNK):
            result = await self._retrieval.retrieve(
                reading, RetrievalAnchors(graph_ids=chunk),
                RetrievalBounds(0, 1, _CHUNK, start, ends, ceiling=ends), now=ends)
            if result.status == "unavailable":
                raise RetrievalUnavailableError(result.cause or "day_rows_unavailable")
            rows.update({row.graph_id: {
                "text": render_graph_content(row.content),
                "persons": sorted({i.id for i in row.identities if i.id})}
                for row in result.rows if row.graph_id in chunk})
        if set(rows) != set(ids):
            raise RetrievalUnavailableError("day_rows_unavailable: an input could not be read")
        return rows
