"""The sandbox's read of each history table's apply time A_t, for the run receipt.

A past-time read takes a backfill version as proof only from A_t
(`nora.memory.adapters.query_engine_rows.apply_time`). The sandbox reads the
same expression for every table the clock projection reads, so a run records
the bound it ran under, or why there was none.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncConnection

from nora import memory as memory_area
from nora.subject.eval_evidence import current

#: Every history table a read at a clock shows a field from, beyond the row's
#: own table, then the interval tables whose fields are revised in place.
APPLY_TIME_TABLES = (
    "media_objects",
    "social_item_state",
    "presence_derived_places",
    "messages",
    "message_edit",
    "rollup_build",
    "presence_stays",
    "presence_trips",
    "presence_places",
    "rollup_colocation",
    "rollup_outing",
)

ApplyTimeCause = Literal["no_captured_version", "backfill_after_capture"]


@dataclass(frozen=True, slots=True)
class ApplyTime:
    table: str
    at: datetime | None
    cause: ApplyTimeCause | None = None

    def receipt(self) -> dict[str, str]:
        if self.at is not None:
            return {"status": "ok", "apply_time": self.at.isoformat()}
        return {"status": "unknown", "cause": str(self.cause)}


async def measure_apply_times(conn: AsyncConnection) -> tuple[ApplyTime, ...]:
    """A_t for each table in `APPLY_TIME_TABLES`, or UNKNOWN with its cause."""
    measured = []
    for table in APPLY_TIME_TABLES:
        at, first = await memory_area.wire.read_apply_time(conn, table)
        cause: ApplyTimeCause | None = None
        if at is None:
            cause = "no_captured_version" if first is None else "backfill_after_capture"
        measured.append(ApplyTime(table, at, cause))
    return tuple(measured)


def apply_time_receipt(times: tuple[ApplyTime, ...]) -> dict[str, dict[str, str]]:
    """The run receipt's `apply_times` section: each table's A_t or its cause."""
    return {time.table: time.receipt() for time in times}


async def record_apply_times(conn: AsyncConnection) -> None:
    """Record a drawn sandbox's apply times once, as the run's `apply_times` evidence."""
    if (evidence := current()) is not None:
        evidence.record("apply_times", tables=apply_time_receipt(await measure_apply_times(conn)))
