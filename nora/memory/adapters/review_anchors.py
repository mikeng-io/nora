"""Select the current review docket and its citable graph evidence."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.memory.adapters.query_engine import open_mechanical_graph
from nora.memory.adapters.query_engine_review import (
    audience_guess_ids,
    due_guesses,
    lesson_evidence_ids,
)
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.domain.pass_inputs import ReviewCursor, ReviewInput, ReviewTarget
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime, GraphRow
from nora.memory.domain.retrieval import RetrievalScope, RetrievalUnavailableError

_STATES = ("live", "awaiting_weighing")
# ponytail: show the lesson tally and at most three counted verdicts, contradictions first.
_LESSON_VERDICT_CAP = 3
# Shown three due guesses, most runs of the real judge ended with nothing saved; shown one, none.
_DUE_ROWS_PER_RUN = 1


class SqlReviewTargets:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def due_review_targets(self, unit: str, now: datetime) -> tuple[ReviewTarget, ...]:
        budget = GraphReadBudget(128, 128, 1, 1, 128, 12)
        async with open_mechanical_graph(self._engine, unit, GraphReadTime(now), budget) as graph:
            return tuple([target async for page in graph.review_targets() for target in page])

    async def upcoming_guesses(
        self, unit: str, after: datetime, until: datetime,
    ) -> tuple[tuple[datetime, str | None], ...]:
        """Guesses whose review window closes in `(after, until]`."""
        c = CLAIM.c
        statement = (
            due_guesses(unit, until)
            .with_only_columns(c.window_end, c.origin_room)
            .where(c.window_end > after)
            .order_by(c.window_end, c.id)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(statement)).all()
        return tuple((row.window_end, row.origin_room) for row in rows)


@dataclass(frozen=True, slots=True)
class ReviewAnchors:
    due: tuple[str, ...]
    evidence: tuple[tuple[str, str], ...]
    cursor: ReviewCursor | None
    since: datetime | None
    partial: str | None = None


async def review_anchors(
    read: SqlGraphRead,
    data: ReviewInput,
    now: datetime,
    scope: RetrievalScope,
) -> ReviewAnchors:
    room_aliases = (
        tuple(sorted(scope.search_rooms or ())) if scope.whole_unit else
        tuple(ref for ref, key in scope.room_keys.items() if key == scope.room)
    )
    guessed = await audience_guess_ids(
        read._conn,
        read.unit,
        now,
        room_aliases,
        data.guesses,
        include_roomless=scope.whole_unit,
        cap=read._budget.candidates + 1,
    )
    cap = read._budget.candidates
    keys = tuple(dict.fromkeys((*data.lessons, *guessed)))
    readback = await read.open_rows(keys[:cap])
    if readback.status == "unavailable":
        raise RetrievalUnavailableError(readback.cause or "review_targets_unavailable")
    chosen = [
        row
        for row in readback.values
        if row.kind == "claim"
        and row.state in ("live", "awaiting_weighing")
        and row.image is not None
        and (
            row.image.get("origin_room") in room_aliases
            or (row.image.get("origin_room") is None and scope.whole_unit)
        )
    ]
    priority = {
        row.graph_id: (0 if row.graph_id in data.lessons else 1, row.graph_id) for row in chosen
    }
    after = data.after.target if data.after is not None else None
    chosen.sort(
        key=lambda row: (
            after is not None and priority[row.graph_id] <= after,
            *priority[row.graph_id],
        )
    )
    page = chosen[:_DUE_ROWS_PER_RUN]
    return await _review_page(read, page, priority, now, incomplete=len(keys) > cap)


async def _review_page(
    read: SqlGraphRead,
    chosen: list[GraphRow],
    priority: dict[str, tuple[int, str]],
    now: datetime,
    *,
    incomplete: bool,
) -> ReviewAnchors:
    due: list[str] = []
    evidence: list[tuple[str, str]] = []
    cursor = None
    since = None
    partial = "review_target_bound" if incomplete else None
    for target in chosen:
        id_ = target.graph_id
        raw_end = (target.image or {}).get("window_end")
        if isinstance(raw_end, str):
            end = datetime.fromisoformat(raw_end)
            found = await read.later_items(id_, end, require_subject=True)
            fact_cap = 2
        else:
            ids = await lesson_evidence_ids(read._conn, read.unit, id_, now)
            found = await read.open_rows(ids, projection="structure")
            fact_cap = 1 + _LESSON_VERDICT_CAP
        if found.status == "unavailable":
            partial = partial or found.cause
        elif found.stop is not None:
            partial = partial or f"{found.stop.operation}_{found.stop.bound}"
        covering = found.values[:fact_cap]
        since = min(since or now, *(row.event_time or now for row in (target, *covering)))
        due.append(id_)
        evidence.extend((row.graph_id, id_) for row in covering)
        cursor = ReviewCursor(priority[id_])
    return ReviewAnchors(tuple(due), tuple(evidence), cursor, since, partial)
