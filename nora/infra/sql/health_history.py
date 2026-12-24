"""What `source_health` says of each of Nora's own parts, now and over the last days.

One fold, in the database: readings become pieces of one state, a part's tracks are counted
together, and equal neighbours are one stretch. It takes no lock and never reads `detail`."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any, cast, get_args

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.source_health import (
    OUTCOME_REASONS,
    OUTCOME_STATES,
    FaultReason,
    HealthTrack,
    PartNow,
    PartPast,
    PartState,
    RecordedPart,
    Stretch,
)
from nora.infra.sql.schema import SOURCE_HEALTH

_DAY_MS = 86_400_000
#: The furthest back the interruptions of a part go.
HISTORY_MS = 90 * _DAY_MS
#: How far back a part's present state is followed to its beginning. The same for every part and
#: every state, so the list costs as much when all of her failed long ago as when all is well.
LOOK_BACK_MS = _DAY_MS

_STATES: tuple[PartState, ...] = get_args(PartState)
_RANK = {state: rank for rank, state in enumerate(_STATES)}
_OK, _DEGRADED, _UNAVAILABLE, _UNKNOWN = (_RANK[state] for state in _STATES)
_REASONS: tuple[FaultReason, ...] = tuple(sorted(set(OUTCOME_REASONS.values())))


def _of(h: Any, track: HealthTrack, now_ms: int) -> sa.ColumnElement[bool]:
    """A track's readings; `cleared` is an operator's act and none."""
    return sa.and_(h.source == track.source, h.scope == track.scope, h.at_ms <= now_ms,
                   h.outcome != "cleared")


def _begun(
    parts: Sequence[RecordedPart], *, now_ms: int, state_only: Collection[str] = (),
) -> Any:
    """When each part was first recorded; nobody looks for one of `state_only`."""
    h = SOURCE_HEALTH.c
    firsts = sa.union_all(*(sa.select(
        sa.literal(part.id).label("part"),
        sa.cast(sa.null(), sa.BigInteger).label("at_ms") if part.id in state_only
        else sa.select(h.at_ms).where(_of(h, track, now_ms)).order_by(h.at_ms).limit(1)
        .scalar_subquery().label("at_ms"),
    ) for part in parts for track in part.tracks)).subquery().c
    return sa.select(firsts.part, sa.func.min(firsts.at_ms).label("first_ms")).group_by(
        firsts.part).subquery()


def _readings(
    parts: Sequence[RecordedPart], *, start_ms: int, now_ms: int,
    state_only: Collection[str] = (),
) -> Any:
    """Every track's readings after `start_ms`, and the one that says how it was entered."""
    # Each track is named by value, so the planner knows how many rows of the index it asks for.
    h = SOURCE_HEALTH.c
    selects = []
    for number, (part, track) in enumerate((p, t) for p in parts for t in p.tracks):
        mine = sa.select(
            sa.literal(number).label("track"), sa.literal(part.id).label("part"),
            sa.literal(part.silence_ms, sa.BigInteger).label("silence_ms"),
            sa.literal(part.stands_ms, sa.BigInteger).label("stands_ms"),
            h.at_ms, h.id, h.outcome,
        ).where(_of(h, track, now_ms))
        newest = mine.order_by(h.at_ms.desc(), h.id.desc()).limit(1)
        if part.id in state_only:
            selects.append(sa.select(newest.subquery()))
        else:
            entering = newest.where(h.at_ms <= start_ms)
            selects += [sa.select(entering.subquery()), *_told_apart(
                mine.where(h.at_ms > start_ms), part.silence_ms)]
    return sa.union_all(*selects).subquery()


def _told_apart(readings: Any, silence_ms: int) -> tuple[Any, Any]:
    """The readings that can tell something: of a span too short to hold a silence, in which all
    say the same, only the first and the last."""
    r = readings.subquery().c
    spans = sa.select(
        r.track, r.part, r.silence_ms, r.stands_ms,
        sa.func.min(r.at_ms).label("first_ms"), sa.func.max(r.at_ms).label("last_ms"),
        sa.func.min(r.id).label("first_id"), sa.func.max(r.id).label("last_id"),
        sa.func.min(r.outcome).label("outcome"),
        (sa.func.min(r.outcome) == sa.func.max(r.outcome)).label("alike"),
    ).group_by(r.track, r.part, r.silence_ms, r.stands_ms, r.at_ms // silence_ms).cte().c
    ends = sa.values(sa.column("last", sa.Boolean), name="ends").data([(False,), (True,)])
    alike = sa.select(
        spans.track, spans.part, spans.silence_ms, spans.stands_ms,
        sa.case((ends.c.last, spans.last_ms), else_=spans.first_ms).label("at_ms"),
        sa.case((ends.c.last, spans.last_id), else_=spans.first_id).label("id"), spans.outcome,
    ).select_from(spans.track.table.join(ends, sa.or_(
        ~ends.c.last, spans.last_ms > spans.first_ms))).where(spans.alike)
    mixed = readings.join(spans.track.table, sa.and_(
        ~spans.alike, SOURCE_HEALTH.c.at_ms.between(spans.first_ms, spans.last_ms)))
    return alike, mixed


def _pieces(readings: Any, *, start_ms: int, now_ms: int) -> Any:
    """What each track was, a reading holding until the next; only the changes are kept."""
    r = readings.c

    def beside(function: Any, value: Any, of: Any) -> Any:
        """The value of the next or the last reading; at one moment the last written counts."""
        return function(value).over(partition_by=of.track, order_by=(of.at_ms, of.id))

    read = sa.select(
        r.track, r.part, r.silence_ms, r.stands_ms, r.at_ms, r.id,
        sa.case({outcome: _RANK[state] for outcome, state in OUTCOME_STATES.items()},
                value=r.outcome, else_=_UNKNOWN).label("rank"),
        sa.case(dict(OUTCOME_REASONS), value=r.outcome).label("reason"),
        beside(sa.func.lead, r.at_ms, r).label("following"),
    ).subquery().c
    # A good reading followed by silence is unknown from there. A fault carries on to the next
    # reading, but the last one says nothing of now once it is too old.
    lasted = sa.func.coalesce(read.following, now_ms) - read.at_ms
    held = sa.select(
        read.track, read.part, read.at_ms, read.id, read.reason, sa.case(
            (sa.and_(read.rank == _OK, lasted > read.silence_ms), _UNKNOWN),
            (sa.and_(read.following.is_(None), lasted > read.stands_ms), _UNKNOWN),
            else_=read.rank).label("rank"),
    ).subquery().c
    told = sa.select(held.track, held.part, held.at_ms, held.id, held.rank, sa.case(
        (held.rank.in_((_DEGRADED, _UNAVAILABLE)), held.reason)).label("reason")).subquery().c
    c = sa.select(*told, beside(sa.func.lag, told.rank, told).label("rank_before"),
                  beside(sa.func.lag, told.reason, told).label("reason_before")).subquery().c
    # Clipped last: a clipped time in the window's order would sort every reading again.
    return sa.select(
        c.part, sa.func.greatest(c.at_ms, start_ms).label("at_ms"), c.rank, c.reason,
        c.rank_before, c.reason_before,
    ).where(sa.or_(
        c.rank.is_distinct_from(c.rank_before), c.reason.is_distinct_from(c.reason_before),
    )).subquery()


def _stretches(pieces: Any) -> Any:
    """What each part was: its tracks counted together, and equal neighbours joined."""
    p = pieces.c

    def running(after: Any, before: Any) -> Any:
        change = sa.case((after, 1), else_=0) - sa.case((before, 1), else_=0)
        return sa.func.sum(change).over(partition_by=p.part, order_by=p.at_ms)

    counts = sa.select(
        p.part, p.at_ms, running(sa.true(), p.rank_before.is_not(None)).label("tracks"),
        *(running(p.rank == rank, p.rank_before == rank).label(name) for name, rank in (
            ("unavailable", _UNAVAILABLE), ("degraded", _DEGRADED), ("unknown", _UNKNOWN))),
        *(running(p.reason == reason, p.reason_before == reason).label(reason)
          for reason in _REASONS),
    ).subquery().c
    failing = counts.unavailable + counts.degraded
    # All tracks down is down, some is slow. A reason is given when every failing track gives it.
    states = sa.select(counts.part, counts.at_ms, sa.case(
        (counts.unavailable == counts.tracks, _UNAVAILABLE), (failing > 0, _DEGRADED),
        (counts.unknown > 0, _UNKNOWN), else_=_OK).label("rank"), sa.case(
        *((sa.and_(failing > 0, counts[reason] == failing), reason)
          for reason in _REASONS)).label("reason"),
    ).distinct().subquery()
    s = states.c

    def before(value: Any) -> Any:
        return sa.func.lag(value).over(partition_by=s.part, order_by=s.at_ms)

    compared = sa.select(states, before(s.rank).label("rank_before"),
                         before(s.reason).label("reason_before")).subquery().c
    begun = sa.select(compared.part, compared.at_ms, compared.rank, compared.reason).where(sa.or_(
        compared.rank.is_distinct_from(compared.rank_before),
        compared.reason.is_distinct_from(compared.reason_before),
    )).subquery()
    return sa.select(begun, sa.func.lead(begun.c.at_ms).over(
        partition_by=begun.c.part, order_by=begun.c.at_ms).label("until_ms")).subquery()


def _reason(value: str | None) -> FaultReason | None:
    return cast("FaultReason | None", value)


class SqlHealthHistory:
    """Reads the record alone, in one statement an answer: no bridge, collector or other process
    is asked. A failed read raises, so its caller says unavailable."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def present(
        self, parts: Sequence[RecordedPart], *, now_ms: int, state_only: Collection[str] = (),
    ) -> dict[str, PartNow]:
        """Each part's present state; one without a record is unknown since nobody knows when. Of
        those in `state_only` nothing else is told, and one reading of each track is read however
        many there are: the time an answer takes would tell how often positions are read."""
        if not parts:
            return {}
        start = now_ms - LOOK_BACK_MS
        found = _stretches(_pieces(
            _readings(parts, start_ms=start, now_ms=now_ms, state_only=state_only),
            start_ms=start, now_ms=now_ms))
        latest = sa.select(found).ext(distinct_on(found.c.part)).order_by(
            found.c.part, found.c.at_ms.desc()).subquery()
        known = _begun(parts, now_ms=now_ms, state_only=state_only)
        told = sa.select(known, latest.c.rank, latest.c.reason, latest.c.at_ms).select_from(
            known.outerjoin(latest, latest.c.part == known.c.part))
        async with self._engine.connect() as conn:
            rows = {row.part: row for row in (await conn.execute(told)).all()}
        told_now = {part.id: _now(rows.get(part.id), start) for part in parts}
        return {part: PartNow(now.state) if part in state_only else now
                for part, now in told_now.items()}

    async def past(
        self, part: RecordedPart, *, since_ms: int, now_ms: int, limit: int,
    ) -> PartPast:
        """The part's stretches that were not well, from `since_ms`, 90 days ago or its first
        record, whichever is latest; with more than `limit`, from the oldest one returned."""
        start = min(max(since_ms, now_ms - HISTORY_MS), now_ms)
        found = _stretches(_pieces(
            _readings((part,), start_ms=start, now_ms=now_ms), start_ms=start, now_ms=now_ms))
        newest = sa.select(found).where(found.c.rank != _OK).order_by(
            found.c.at_ms.desc()).limit(limit + 1).subquery()
        known = _begun((part,), now_ms=now_ms)
        told = sa.select(known.c.first_ms, newest).select_from(
            known.outerjoin(newest, sa.true())).order_by(newest.c.at_ms.desc())
        async with self._engine.connect() as conn:
            rows = (await conn.execute(told)).all()
        if rows[0].first_ms is None:
            return PartPast((), now_ms, now_ms)
        start = max(start, rows[0].first_ms)
        stretches = tuple(
            Stretch(_STATES[r.rank], _reason(r.reason), r.at_ms, r.until_ms)
            for r in rows[:limit] if r.rank is not None)
        if len(rows) > limit:
            start = stretches[-1].from_ms
        return PartPast(stretches, start, now_ms)


def _now(row: Any, start_ms: int) -> PartNow:
    """A state that was already there at `start_ms` began at a time nobody looked for."""
    if row is None or row.rank is None:
        return PartNow(recorded_since_ms=row.first_ms if row is not None else None)
    state = _STATES[row.rank]
    dated = state != "ok" and row.at_ms > start_ms
    return PartNow(state, _reason(row.reason), row.at_ms if dated else None, row.first_ms)
