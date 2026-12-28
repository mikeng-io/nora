"""End without a word what came due in a unit while it was off, before anything looks at it."""

import logging
from collections import defaultdict
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.source_coverage import CoverageReference, judge
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS_CLAIM
from nora.infra.sql.cognitive_graph_store import RowData, SqlCognitiveGraph
from nora.infra.sql.item_registration import units_on
from nora.infra.sql.revisions import SqlRevisionStore
from nora.infra.sql.source_coverage import epoch_millis
from nora.memory.adapters.graph_clock import (
    _deadlines,
    _occurrence,
    _publish,
    scheduled_intentions,
)
from nora.memory.adapters.intention_verdicts import record_intention_verdicts
from nora.memory.adapters.proactive_claims import published_occurrences
from nora.memory.domain.time_trigger import decode_time_trigger

log = logging.getLogger(__name__)

#: Why an occurrence closed that nobody was told of.
WHILE_OFF = "unit_was_off"


class SqlPutBack:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._graph = SqlCognitiveGraph(engine)
        self._revisions = SqlRevisionStore(engine)
        #: The units whose past while they were off is settled, by since when they are on again.
        self._settled: dict[str, datetime] = {}

    async def units_ready(self, now: datetime) -> frozenset[str] | None:
        """The units whose plans and changes may be looked at: on, with nothing left from while they
        were off. One that cannot be settled waits by itself. None where every unit counts.
        Raises when the record of the units cannot be read, which says nothing of any."""
        on = units_on(self._engine)
        if on is None:
            return None
        since = await self._revisions.units_since()
        return frozenset([unit for unit in sorted(on)
                          if unit not in since or await self._ready(unit, since[unit], now)])

    async def _ready(self, unit: str, since: datetime, now: datetime) -> bool:
        # A replay's clock can stand before the return, when nothing was missed yet.
        if since > now or self._settled.get(unit) == since:
            return True
        try:
            await self.settle(unit, since, now)
        except Exception:
            log.exception("what came due while a unit was off is not settled")
            return False
        self._settled[unit] = since
        return True

    async def settle(self, unit: str, since: datetime, now: datetime) -> None:
        """Leave no plan of `unit` to catch up with from before `since`: one whose time is over
        ends, and one that repeats goes on with its next time. Done twice it changes nothing."""
        async with self._engine.begin() as conn:
            # Each loop asks for itself, and two that find it unsettled at once take turns.
            await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
                sa.func.hashtextextended(f"put back:{unit}", 0))))
            rows = await scheduled_intentions(conn, since, unit)
            held = defaultdict(list)
            for one in await published_occurrences(conn, unit, [row["id"] for row in rows]):
                held[one.intention].append(one)
            ended = False
            for row in rows:
                trigger = (decode_time_trigger(row["trigger"])
                           if row["delivery_mode"] == "choose_moment" else None)
                over = min((at for at in _deadlines(row) if at <= since), default=None)
                known = held[row["id"]]
                missed = [one.at for one in known if not one.settled and one.at <= since]
                if trigger is not None:
                    elapsed = trigger.elapsed(since)
                    missed += filter(None, map(trigger.occurrence, range(len(known), elapsed)))
                    if over is None and missed and trigger.occurrence(elapsed) is None:
                        over = missed[-1]
                for at in missed:
                    await self._close(conn, row, at, now)
                if over is not None:
                    await self._graph.end_intention_by_clock_in(
                        conn, row, _ending(row, over), ended_at=over, room=None)
                    ended = True
            if ended:
                await record_intention_verdicts(
                    conn, self._graph, lambda: now, unit=unit, cover=_nothing_seen, quiet=True)

    async def _close(
        self, conn: AsyncConnection, row: RowData, at: datetime, now: datetime,
    ) -> None:
        await _publish(conn, row, "intention_due", at)
        closed = {"state": "closed", "settled": now, "close_reason": WHILE_OFF}
        await conn.execute(insert(GRAPH_STIMULUS_CLAIM).values(
            unit=row["unit"], kind="intention_due", graph_id=row["id"],
            occurrence=_occurrence(at), claimant="proactive", claimed=now,
            pass_id=f"off:{row['id']}", **closed,
        ).on_conflict_do_update(constraint="pk_graph_stimulus_claim", set_=closed))


def _ending(row: RowData, over: datetime) -> str:
    given_up = over != row["deadline"] and over in _deadlines(row)
    return "dropped" if given_up or row["form"] != "achieve" else "unknown"


async def _nothing_seen(row: RowData) -> CoverageReference:
    """Nobody looked while the unit was off, so no reading covers the time."""
    end = epoch_millis(row["deadline"])
    return judge(CoverageReference("deadline", (), end, end, observed_ms=end, recorded_ms=end,
                                   max_gap_ms=0), [])
