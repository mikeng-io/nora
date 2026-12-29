"""What a wake finds beside its walk: each talk, picture and post that came in asks for its like in
meaning, and for what names the same entities."""

import asyncio
import logging
from dataclasses import replace
from datetime import datetime
from itertools import zip_longest

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.memory.adapters.named_entities import naming_alike
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_load import load_selected
from nora.memory.adapters.query_engine_matches import exchange_rows
from nora.memory.adapters.query_engine_search import stored_vector
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime, SeedWindow
from nora.memory.domain.retrieval import (
    RETRIEVAL_TIMEOUT_SECONDS,
    ReadingRoom,
    RetrievalResult,
    RetrievedRow,
)

log = logging.getLogger("nora.memory.query")

#: Each question is one search by meaning and one by the entities that are named.
MAX_QUESTIONS = 6


class SqlWakeQuestions:
    def __init__(
        self, engine: AsyncEngine, access: IdentityAccess, lineage: LineagePolicy, model: str,
    ) -> None:
        self._engine = SqlGraphQueryEngine(engine, access, lineage)
        self._model = model

    async def add_to(
        self, base: RetrievalResult, came_in: tuple[str, ...], room: ReadingRoom,
        concerns: frozenset[str], as_of: datetime | None, now: datetime, until: float,
    ) -> RetrievalResult:
        """The finished read `base` with what is like its input, in half the places its walk had.
        Whatever happens here until the event-loop time `until`, no row is lost to it."""
        walked = sorted((row for row in base.rows if row.distance), key=lambda row: row.distance)
        free = max(len(walked), base.bounds.rows - len(base.rows) + len(walked))
        if not came_in or free < 2:
            return base
        found: tuple[RetrievedRow, ...] = ()
        cause = None
        try:
            async with asyncio.timeout_at(until):
                found, cause = await self._find(
                    base, came_in, room, concerns, as_of, now, until, free // 2)
        except TimeoutError:
            cause = "questions_time"
        except Exception as exc:  # noqa: BLE001 - the pass has its read already
            log.warning("the questions of a wake failed: %s", type(exc).__name__)
            cause = "question_unread"
        # What is found takes the places of what the walk reached last; nothing found takes none.
        far = {row.graph_id for row in walked[free - len(found):]}
        limits = (*base.limits, *(("rows",) if far else ()), *(("depth",) if found else ()))
        return replace(
            base, rows=(*(row for row in base.rows if row.graph_id not in far), *found),
            status="partial" if cause or limits else base.status,
            limits=tuple(dict.fromkeys(limits)), cause=base.cause or cause,
            new_count=base.new_count - len(far) + len(found),
        )

    async def _find(
        self, base: RetrievalResult, came_in: tuple[str, ...], room: ReadingRoom,
        concerns: frozenset[str], as_of: datetime | None, now: datetime, until: float, places: int,
    ) -> tuple[tuple[RetrievedRow, ...], str | None]:
        bounds, loop = base.bounds, asyncio.get_running_loop()
        # A third of the time is for loading what the first questions found.
        asking_until = until - (until - loop.time()) / 3
        time = GraphReadTime(
            bounds.ceiling or now, bounds.ceiling, as_of if bounds.ceiling is None else None,
            SeedWindow(bounds.since, bounds.until))
        size = 2 * bounds.rows
        budget = GraphReadBudget(
            size, size, 8, 2 * size * (bounds.fan_out + 1), size, RETRIEVAL_TIMEOUT_SECONDS)
        async with self._engine.open_audience(room, concerns, time, budget) as read:
            read.reuse_retrieval_work()
            opened = await read.open_rows(came_in, projection="structure")
            rows = [row for row in opened.values if not row.deleted_source]
            messages = tuple(row.graph_id for row in rows if row.source == "messages")
            talks = await exchange_rows(read, messages)
            asking = tuple(dict.fromkeys(
                row.graph_id for part in (
                    talks.values(),
                    (row for row in rows if row.source in ("media_item", "social_item")))
                for row in sorted(part, key=lambda row: row.event_time or now, reverse=True)))
            unread = opened.status != "ok" or len(talks) < len(messages)
            cause = "question_unread" if unread or len(asking) > MAX_QUESTIONS else None
            known = {*came_in, *asking, *(
                row.graph_id for part in (base, base.claims) if part for row in part.rows)}
            lists = []
            for graph_id in asking[:MAX_QUESTIONS]:
                if loop.time() >= asking_until:
                    cause = cause or "questions_time"
                    break
                vector = await stored_vector(
                    read._conn, read.unit, time, self._model, graph_id)
                near: list[str] = []
                if vector is None:
                    cause = cause or "question_without_vector"
                else:
                    like = await read.vector(vector, self._model)
                    if like.status == "unavailable":
                        cause = cause or "question_unread"
                    near = [row.graph_id for row in like.values]
                named = await naming_alike(read, graph_id, bounds.fan_out + 1)
                lists += [[key for key in keys if key not in known] for keys in (near, named)]
            turns = dict.fromkeys(key for turn in zip_longest(*lists) for key in turn if key)
            found = await load_selected(
                read, dict.fromkeys(tuple(turns)[:places], 0), frozenset(), fan_out=bounds.fan_out)
            return tuple(row for row in found if row.unavailable is None), cause
