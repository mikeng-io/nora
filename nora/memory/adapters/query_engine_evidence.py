"""Read later evidence from the subjects reached from admitted claims."""

import asyncio
from collections import defaultdict
from datetime import datetime
from time import monotonic
from typing import TYPE_CHECKING

import sqlalchemy as sa

from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_find import find
from nora.memory.adapters.query_engine_ranges import about_items, count_since
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.domain.query_engine import (
    NEWER_ITEMS,
    GraphReadResult,
    GraphRow,
    GraphStop,
    OutsideSeedWindow,
)

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_session import SqlGraphRead


async def later_evidence(
    read: "SqlGraphRead",
    keys: tuple[str, ...],
    until: datetime,
    *,
    require_subject: bool = False,
) -> GraphReadResult[tuple[str, GraphRow]]:
    if read._closed:
        return GraphReadResult("unavailable", cause="snapshot_closed")
    cap = min(read._budget.anchors, read._budget.candidates)
    started = monotonic()
    deadline = asyncio.timeout_at(read._deadline)
    try:
        async with deadline:
            roots = {
                row.graph_id: row.asserted_at
                for row, _ in await read._open(keys[:cap], "structure")
                if row.kind == "claim" and row.asserted_at is not None and not row.deleted_source
            }
            if require_subject and not roots:
                raise GraphReadError("review_subject_unavailable")
            links, endpoints = await read.edge_batch(tuple(roots), ("about",))
            if links.status == "unavailable":
                raise GraphReadError(links.cause or "subject_evidence_unavailable")
            subjects: dict[str, dict[str, GraphRow]] = defaultdict(dict)
            for row in links.values:
                if row.edge is not None and row.edge.source in roots:
                    key = row.edge.target
                    subjects[row.edge.source][key] = endpoints[key]
            if require_subject and not subjects and links.stop is None:
                raise GraphReadError("review_subject_unavailable")
            window_end = min(until, read._time.event_ceiling or until)
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
        cause = statement_failure("later_evidence", exc, started, expired=deadline.expired())
        return GraphReadResult("unavailable", cause=cause)
    if not subjects:
        return GraphReadResult("ok", stop=links.stop)
    about: dict[str, list[str]] = defaultdict(list)
    people: dict[str, str | None] = {}
    for root, related in subjects.items():
        for key, row in related.items():
            about[key].append(root)
            people[key] = row.pointer[1] if row.pointer and row.pointer[0] == "identity" else None
    first = min(roots[root] for root in subjects)
    found = await find(read, about_items(read, people, first, window_end), None,
                       keep=lambda row: row.kind == "item" and row.state == "live", within=cap)
    selected = sorted({
        (root, row.graph_id): (root, row)
        for one, row in zip(found.asked, found.values, strict=True)
        for root in about[one.group]
        if row.asserted_at is not None and roots[root] < row.asserted_at <= window_end
    }.values(), key=lambda pair: (
        -(pair[1].asserted_at or until).timestamp(), pair[1].graph_id, pair[0]))
    # Notes about one subject share what came after them, so an item has one place for all.
    items = list({row.graph_id: row for _, row in selected}.values())
    shown = {row.graph_id for row in items[:read._budget.rows]}
    stop = (GraphStop("range", "anchors" if cap == read._budget.anchors else "candidates")
            if len(keys) > cap else found.stop or (
                GraphStop("range", "rows") if len(items) > read._budget.rows else links.stop))
    return GraphReadResult(
        found.status, tuple(pair for pair in selected if pair[1].graph_id in shown), stop,
        found.cause, _outside(read, items, None if found.stop is None else first))


def _outside(
    read: "SqlGraphRead", items: list[GraphRow], unread_since: datetime | None,
) -> OutsideSeedWindow:
    """Whether an item lies outside the time that is read, or one not looked at may."""
    window = read._time.seed_window
    if any(row.event_time and not read._time.admits_seed(row.event_time) for row in items):
        return "witness"
    return "unproved" if window and unread_since and unread_since < window.since else "none"


async def newer_items(
    read: "SqlGraphRead", room: str, since: tuple[datetime, ...], until: datetime,
) -> GraphReadResult[int | None]:
    """How many items of a room its readers may see after each of `since`, from one read of its
    newest. One more than `NEWER_ITEMS` stands for all beyond; None where that cannot be told."""
    if read._closed or read._audience is None or not since:
        return GraphReadResult("unavailable", cause="reading_room_unavailable")
    keys = read._audience.scope.room_keys
    canonical = keys.get(room, room)
    aliases = tuple(alias for alias, key in keys.items() if key == canonical)
    if not aliases or not read.shows_origin(room):
        return GraphReadResult("unavailable", cause="reading_room_unavailable")
    until = min(until, read._time.event_ceiling or until)
    return await count_since(read, aliases, since, until, NEWER_ITEMS)
