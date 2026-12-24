"""Select the current review docket and its citable graph evidence."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.lineage import PLAY, PRESENCE, SOCIAL, Lineage, split_room
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.item_registration import epoch_ms
from nora.memory.adapters.query_engine import open_mechanical_graph
from nora.memory.adapters.query_engine_review import (
    audience_guess_ids,
    due_guesses,
    exchanges_after,
    lesson_evidence_ids,
    stays_after,
)
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.adapters.review_grades import _healthy_evidence
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.pass_inputs import ReviewCursor, ReviewInput, ReviewTarget
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime, GraphRow
from nora.memory.domain.retrieval import RetrievalScope, RetrievalUnavailableError

_STATES = ("live", "awaiting_weighing")
# ponytail: show the lesson tally and at most three counted verdicts, contradictions first.
_LESSON_VERDICT_CAP = 3
# ponytail: a source down for its first three records after the window shows none.
_SOURCE_RECORD_CAP = 3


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
class SourceRecord:
    """A computed record that shows a guess's source was working after its window ended."""

    graph_id: str
    kind: Literal["exchange", "stay"]
    subject: str  # The canonical room of an exchange, or the person of a stay.
    began: datetime
    ended: datetime


@dataclass(frozen=True, slots=True)
class ReviewAnchors:
    due: tuple[str, ...]
    evidence: tuple[tuple[str, str], ...]
    cursor: ReviewCursor | None
    since: datetime | None
    partial: str | None = None
    sources: Mapping[str, SourceRecord] = field(default_factory=dict)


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
    page = declaration("review").bounds(now).rows // (2 + _LESSON_VERDICT_CAP)
    aliases = {ref: scope.room_keys[ref] for ref in room_aliases if ref in scope.room_keys}
    return await _review_page(
        read, chosen[:page], priority, now, aliases, incomplete=len(keys) > cap,
    )


async def _review_page(
    read: SqlGraphRead,
    chosen: list[GraphRow],
    priority: dict[str, tuple[int, str]],
    now: datetime,
    aliases: Mapping[str, str],
    *,
    incomplete: bool,
) -> ReviewAnchors:
    due: list[str] = []
    evidence: list[tuple[str, str]] = []
    sources: dict[str, SourceRecord] = {}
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
            async with asyncio.timeout_at(read._deadline):
                record = await _source_record(read, target, end, now, aliases)
            if record is not None:
                sources[id_] = record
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
    return ReviewAnchors(tuple(due), tuple(evidence), cursor, since, partial, sources)


async def _source_record(
    read: SqlGraphRead, guess: GraphRow, end: datetime, now: datetime, aliases: Mapping[str, str],
) -> SourceRecord | None:
    """The first record after `end` that admission would accept, from what the guess rests on."""
    image = guess.image or {}
    origin = image.get("origin_room")
    entries = tuple(Lineage.from_json(image.get("lineage"), origin=origin).entries())
    people = {entry.subject for entry in entries if entry.kind == PRESENCE and entry.subject}
    until = min(now, read._time.event_ceiling or now)
    kind: Literal["exchange", "stay"] = "stay" if people else "exchange"
    if people:
        found = await stays_after(
            read._conn, read.unit, tuple(sorted(people)), end, until, _SOURCE_RECORD_CAP,
        )
    elif any(entry.kind in (PRESENCE, SOCIAL, PLAY) for entry in entries):
        return None  # Talk in a room cannot show that another source was working.
    else:
        refs = {origin} if origin else {entry.origin for entry in entries}
        keys = {aliases[ref] for ref in refs if ref in aliases}
        rooms = {split_room(ref) for ref, key in aliases.items() if key in keys}
        found = await exchanges_after(
            read._conn, read.unit,
            tuple(sorted((platform, room) for platform, room in rooms if platform is not None)),
            end, until, _SOURCE_RECORD_CAP,
        )
    readable = await read.open_rows(tuple(row.graph_id for row in found), projection="structure")
    if readable.status == "unavailable":
        raise RetrievalUnavailableError(readable.cause or "source_record_unavailable")
    allowed = {row.graph_id for row in readable.values if row.state == "live"}
    for row in found:
        began, ended = epoch_ms(row.began), epoch_ms(row.ended)
        if row.graph_id in allowed and began is not None and ended is not None and (
            await _healthy_evidence(
                read._conn, {"unit": read.unit, "window_end": end}, (row.graph_id,), lock=False,
            )
        ):
            subject = aliases[row.subject] if kind == "exchange" else row.subject
            return SourceRecord(row.graph_id, kind, subject, began, ended)
    return None
