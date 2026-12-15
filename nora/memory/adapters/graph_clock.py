"""Read due graph schedules and persist their occurrences in Postgres."""

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_stimuli import GraphStimulus, StimulusKind
from nora.domain.ticks import due_tick_of_at, tick_start_ms
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_STIMULUS, INTENTION
from nora.infra.sql.cognitive_graph_store import RowData
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory.domain.time_trigger import aware_instant, decode_time_trigger

_I = INTENTION.c
_C = CLAIM.c
_S = GRAPH_STIMULUS.c


def _deadlines(row: RowData) -> set[datetime]:
    deadlines = {row["deadline"]}
    if row["drop_when_form"] == "deadline":
        value = row["drop_when"]
        deadlines.add(aware_instant(value.get("at") if isinstance(value, dict) else value))
    return deadlines - {None}


def _unpublished_expiry() -> sa.ColumnElement[bool]:
    return ~sa.exists().where(
        _S.unit == _C.unit, _S.graph_id == _C.id, _S.kind == "valid_to",
    )


def _occurrence(at: datetime) -> str:
    return at.astimezone(UTC).isoformat()


async def next_clock_publication(conn: AsyncConnection, unit: str) -> datetime | None:
    """The first scheduled tick Observe still needs to publish for this unit."""
    expiry = await conn.scalar(sa.select(sa.func.min(_C.valid_to)).where(
        _C.unit == unit, _C.state == "live", _unpublished_expiry(),
        ~sa.func.nora_graph_revoked(_C.unit, _C.id),
    ))
    published: dict[tuple[str, str], set[str]] = {}
    for kind, graph_id, occurrence in await conn.execute(
        sa.select(_S.kind, _S.graph_id, _S.occurrence).where(
            _S.unit == unit, _S.kind.in_(("review_time", "deadline", "intention_due")),
        ),
    ):
        published.setdefault((kind, graph_id), set()).add(occurrence)
    times = {expiry} if expiry is not None else set()
    rows = await conn.execute(sa.select(
        _I.id, _I.review_time, _I.deadline, _I.drop_when_form,
        sa.case((_I.drop_when_form == "deadline", _I.drop_when)).label("drop_when"),
        _I.delivery_mode,
        sa.case((_I.trigger["kind"].as_string() == "time", _I.trigger)).label("trigger"),
    ).where(_I.unit == unit, _I.state == "open", ~sa.func.nora_graph_revoked(_I.unit, _I.id)))
    for row in rows.mappings():
        times.update(at for at in _deadlines(row)
                     if _occurrence(at) not in published.get(("deadline", row["id"]), ()))
        review_at = row["review_time"]
        if review_at is not None and _occurrence(review_at) not in published.get(
            ("review_time", row["id"]), (),
        ):
            times.add(review_at)
        if (row["delivery_mode"] == "choose_moment"
                and (trigger := decode_time_trigger(row["trigger"]))):
            at = trigger.occurrence(len(published.get(("intention_due", row["id"]), ())))
            if at is not None:
                times.add(at)
    if not times:
        return None
    return datetime.fromtimestamp(tick_start_ms(due_tick_of_at(min(times))) / 1000, UTC)


class SqlDueSchedules:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def publish_due(self, tick: int, *, unit: str | None = None) -> None:
        boundary = datetime.fromtimestamp(tick_start_ms(tick) / 1000, UTC)
        async with self._engine.begin() as conn:
            await self._intentions(conn, tick, boundary, unit)
            await self._expiries(conn, boundary, unit)

    async def _intentions(
        self, conn: AsyncConnection, tick: int, boundary: datetime, unit: str | None,
    ) -> None:
        stmt = sa.select(INTENTION).where(
            *((_I.unit == unit,) if unit is not None else ()),
            _I.state == "open",
            ~sa.func.nora_graph_revoked(_I.unit, _I.id),
            sa.or_(
                _I.review_time <= boundary, _I.deadline <= boundary,
                _I.drop_when_form == "deadline", _I.delivery_mode == "choose_moment",
            ),
        ).order_by(_I.unit, _I.id).with_for_update(read=True)
        for row in (await conn.execute(stmt)).mappings():
            if row["review_time"] is not None and row["review_time"] <= boundary:
                await _publish(conn, row, "review_time", row["review_time"])
            for at in sorted(at for at in _deadlines(row) if at <= boundary):
                await _publish(conn, row, "deadline", at)
            if row["delivery_mode"] == "choose_moment":
                await self._delivery(conn, tick, row)

    async def _delivery(self, conn: AsyncConnection, tick: int, row: RowData) -> None:
        trigger = decode_time_trigger(row["trigger"])
        if trigger is None or due_tick_of_at(trigger.at) > tick:
            return
        # Only published occurrences advance the recurrence, so restart starts at the first gap.
        published = (await conn.execute(sa.select(sa.func.count()).where(
            _S.unit == row["unit"], _S.graph_id == row["id"], _S.kind == "intention_due",
        ))).scalar_one()
        for at in trigger.due_occurrences(tick, published):
            await _publish(conn, row, "intention_due", at)

    async def _expiries(
        self, conn: AsyncConnection, boundary: datetime, unit: str | None,
    ) -> None:
        stmt = sa.select(_C.unit, _C.id, _C.valid_to, _C.origin_room, _C.identities).where(
            *((_C.unit == unit,) if unit is not None else ()),
            _C.state == "live", _C.valid_to <= boundary,
            _unpublished_expiry(), ~sa.func.nora_graph_revoked(_C.unit, _C.id),
        ).order_by(_C.unit, _C.id).with_for_update(read=True)
        for row in (await conn.execute(stmt)).mappings():
            await _publish(conn, row, "valid_to", row["valid_to"])


async def _publish(
    conn: AsyncConnection, row: RowData, kind: StimulusKind, at: datetime,
) -> None:
    await SqlGraphStimuli.append_in(conn, GraphStimulus(
        row["unit"], kind, row["id"], at, "clock", row["origin_room"],
        row.get("owed_to") or next(iter(row["identities"]), None),
        occurrence=_occurrence(at),
    ))
