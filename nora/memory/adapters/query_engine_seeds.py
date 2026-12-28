"""Confirm ranked seed candidates and their outside-window witness on one read."""

from itertools import islice
from typing import TYPE_CHECKING

from nora.memory.adapters.query_engine_search import WindowCandidates
from nora.memory.domain.query_engine import GraphRow, OutsideSeedWindow

if TYPE_CHECKING:
    from nora.memory.adapters.query_engine_session import SqlGraphRead


async def confirm_seeds(
    read: "SqlGraphRead", ids: tuple[str, ...], outside: WindowCandidates | None = None,
    *, limit: int | None = None, stop_at_slots: bool = False,
) -> tuple[tuple[GraphRow, ...], bool, OutsideSeedWindow]:
    time = read._time
    budget = read._budget
    target = budget.rows if limit is None else limit
    confirmed: dict[str, GraphRow] = {}
    cut = False
    pending = iter(ids)
    witnesses = () if outside is None else outside.ids
    witness_ids = frozenset(witnesses)
    window: OutsideSeedWindow = "unproved" if outside is not None and outside.overflow else "none"
    while True:
        batch = tuple(islice(pending, target - len(confirmed)
                             if stop_at_slots else budget.candidates))
        if not batch and not witness_ids:
            return tuple(confirmed.values()), cut, window
        opened = await read._open((*batch, *witnesses), "structure")
        roots = {row.graph_id: row for row, _ in opened if not row.deleted_source}
        if witness_ids:
            resolved, incomplete = await read._resolve_from(
                {key: row for key, row in roots.items() if key in witness_ids}, False,
            )
            if any(row.event_time is not None and not time.admits_seed(row.event_time)
                   for row in resolved):
                window = "witness"
            elif incomplete:
                window = "unproved"
            roots = {key: row for key, row in roots.items() if key not in witness_ids}
        # Only the first admission batch carries witness keys.
        witnesses = ()
        witness_ids = frozenset()
        visible, incomplete = await read._resolve_from(roots, False)
        cut = cut or incomplete
        for row in visible:
            if time.admits_seed(row.event_time):
                confirmed[row.graph_id] = row
            elif row.event_time is not None:
                window = "witness"
        if len(confirmed) >= target:
            return tuple(confirmed.values())[:limit], cut, window
