"""Read later evidence from the subjects reached from admitted claims."""

import asyncio
from collections import defaultdict
from datetime import datetime
from time import monotonic
from typing import TYPE_CHECKING

import sqlalchemy as sa

from nora.memory.adapters.query_engine_diagnostics import statement_failure
from nora.memory.adapters.query_engine_ranges import about_items
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.domain.query_engine import GraphReadResult, GraphRow, GraphStop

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
            evidence = await about_items(
                read._conn, read.unit, _ranges(roots, subjects), window_end, cap,
            )
            items = {
                row.graph_id: row for row, _ in await read._open(
                    tuple(dict.fromkeys(key for _, key in evidence[:cap])), "structure",
                )
                if row.kind == "item" and row.state == "live" and row.source != "source_health"
            }
    except GraphReadError as exc:
        return GraphReadResult("unavailable", cause=str(exc))
    except (sa.exc.SQLAlchemyError, TimeoutError) as exc:
        cause = statement_failure("later_evidence", exc, started, expired=deadline.expired())
        return GraphReadResult("unavailable", cause=cause)
    selected = sorted(
        (
            (root, item) for root, key in evidence[:cap]
            if (item := items.get(key)) is not None
            and item.asserted_at is not None and roots[root] < item.asserted_at <= window_end
        ),
        key=lambda pair: (-(pair[1].asserted_at or until).timestamp(), pair[1].graph_id, pair[0]),
    )
    stop = links.stop
    if len(keys) > cap:
        stop = GraphStop("range", "anchors" if cap == read._budget.anchors else "candidates")
    elif len(evidence) > cap:
        stop = GraphStop("range", "candidates")
    elif len(selected) > read._budget.rows:
        stop = GraphStop("range", "rows")
    return GraphReadResult("partial" if stop else "ok", tuple(selected[:read._budget.rows]), stop)


def _ranges(
    roots: dict[str, datetime], subjects: dict[str, dict[str, GraphRow]],
) -> tuple[tuple[str, tuple[str, ...], tuple[str, ...], datetime], ...]:
    return tuple(
        (
            root, tuple(related),
            tuple(row.pointer[1] for row in related.values()
                  if row.pointer is not None and row.pointer[0] == "identity"),
            roots[root],
        )
        for root, related in subjects.items()
    )
