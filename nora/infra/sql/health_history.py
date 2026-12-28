"""What `source_health` says of each of Nora's own parts, now and over the last days.

One fold, in the database, of the stretches kept beside the readings: they become pieces of one
state, a part's tracks are counted together, and equal neighbours are one stretch of the part. It
takes no lock, and reads neither a reading nor its `detail`."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any, cast, get_args

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.platform_state import NOT_SET_UP
from nora.domain.source_health import (
    OUTCOME_REASONS,
    OUTCOME_STATES,
    STATUS_SCOPE,
    FaultReason,
    HealthTrack,
    PartNow,
    PartPast,
    PartState,
    RecordedPart,
    Stretch,
)
from nora.infra.sql.schema_source_health import SOURCE_HEALTH_STRETCH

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
#: Those that say why nothing is known, and not why something fails.
_WHY_UNKNOWN = frozenset(
    reason for outcome, reason in OUTCOME_REASONS.items() if OUTCOME_STATES[outcome] == "unknown")


def _of(s: Any, track: HealthTrack, now_ms: int) -> sa.ColumnElement[bool]:
    """A track's stretches; `cleared` is an operator's act and none."""
    return sa.and_(s.source == track.source, s.scope == track.scope, s.from_ms <= now_ms,
                   s.outcome != "cleared")


def _absent(part: RecordedPart, *, now_ms: int) -> sa.ColumnElement[bool]:
    """The newest reading of its account, kept for Status alone, says it was never given one."""
    if not part.needs_account:
        return sa.false()
    s = SOURCE_HEALTH_STRETCH.c
    source = part.tracks[0].source

    def newest(scope: str, column: Any) -> Any:
        return sa.select(column).where(_of(s, HealthTrack(source, scope), now_ms)).order_by(
            s.from_ms.desc(), s.id.desc()).limit(1).scalar_subquery()

    return sa.and_(
        newest(STATUS_SCOPE, s.outcome) == NOT_SET_UP,
        sa.func.coalesce(newest("", s.until_ms), 0) <= newest(STATUS_SCOPE, s.until_ms))


def _begun(
    parts: Sequence[RecordedPart], *, now_ms: int, state_only: Collection[str] = (),
) -> Any:
    """When each part was first recorded; nobody looks for one of `state_only`."""
    s = SOURCE_HEALTH_STRETCH.c
    firsts = sa.union_all(*(sa.select(
        sa.literal(part.id).label("part"),
        sa.cast(sa.null(), sa.BigInteger).label("at_ms") if part.id in state_only
        else sa.select(s.from_ms).where(_of(s, track, now_ms)).order_by(s.from_ms).limit(1)
        .scalar_subquery().label("at_ms"),
        _absent(part, now_ms=now_ms).label("absent"),
    ) for part in parts for track in part.tracks)).subquery().c
    return sa.select(
        firsts.part, sa.func.min(firsts.at_ms).label("first_ms"),
        sa.func.bool_or(firsts.absent).label("absent"),
    ).group_by(firsts.part).subquery()


def _readings(
    parts: Sequence[RecordedPart], *, start_ms: int, now_ms: int,
    state_only: Collection[str] = (),
) -> Any:
    """The first and the last reading of each stretch from the one that holds at `start_ms`."""
    # Each track is named by value, so the planner knows how many rows of the index it asks for.
    s = SOURCE_HEALTH_STRETCH.c
    selects = []
    for number, (part, track) in enumerate((p, t) for p in parts for t in p.tracks):
        mine = sa.select(
            sa.literal(number).label("track"), sa.literal(part.id).label("part"),
            sa.literal(part.silence_ms, sa.BigInteger).label("silence_ms"),
            sa.literal(part.stands_ms, sa.BigInteger).label("stands_ms"),
            s.from_ms, sa.func.least(s.until_ms, now_ms).label("until_ms"), s.id, s.outcome,
        ).where(_of(s, track, now_ms))
        newest = mine.order_by(s.from_ms.desc(), s.id.desc()).limit(1)
        if part.id in state_only:
            selects.append(sa.select(newest.subquery()))
        else:
            selects += [sa.select(newest.where(s.from_ms <= start_ms).subquery()),
                        mine.where(s.from_ms > start_ms)]
    told = sa.union_all(*selects).cte("told").c
    whose = (told.track, told.part, told.silence_ms, told.stands_ms)
    return sa.union_all(
        sa.select(*whose, told.from_ms.label("at_ms"), told.id, told.outcome,
                  (told.until_ms > told.from_ms).label("goes_on")),
        sa.select(*whose, told.until_ms, told.id, told.outcome, sa.false()).where(
            told.until_ms > told.from_ms),
    ).subquery()


def _pieces(readings: Any, *, start_ms: int, now_ms: int) -> Any:
    """What each track was, a reading holding until the next; only the changes are kept."""
    r = readings.c

    def beside(function: Any, value: Any, of: Any) -> Any:
        """The value of the next or the last reading; at one moment the last written counts."""
        return function(value).over(partition_by=of.track, order_by=(of.at_ms, of.id))

    read = sa.select(
        r.track, r.part, r.silence_ms, r.stands_ms, r.at_ms, r.id, r.goes_on,
        sa.case({outcome: _RANK[state] for outcome, state in OUTCOME_STATES.items()},
                value=r.outcome, else_=_UNKNOWN).label("rank"),
        sa.case(dict(OUTCOME_REASONS), value=r.outcome).label("reason"),
        beside(sa.func.lead, r.at_ms, r).label("following"),
    ).subquery().c
    # A good reading followed by silence is unknown from there. A fault carries on to the next
    # reading, but the last one says nothing of now once it is too old.
    # Between the two ends of one stretch there was none.
    lasted = sa.case((read.goes_on, 0), else_=sa.func.coalesce(read.following, now_ms) - read.at_ms)
    held = sa.select(
        read.track, read.part, read.at_ms, read.id,
        # Why nothing is known is no longer told once nobody goes on saying it.
        sa.case((sa.and_(read.rank == _UNKNOWN, lasted > read.silence_ms), None),
                else_=read.reason).label("reason"), read.rank.label("read_rank"), sa.case(
            (sa.and_(read.rank == _OK, lasted > read.silence_ms), _UNKNOWN),
            (sa.and_(read.following.is_(None), lasted > read.stands_ms), _UNKNOWN),
            else_=read.rank).label("rank"),
    ).subquery().c
    told = sa.select(held.track, held.part, held.at_ms, held.id, held.rank, sa.case(
        (sa.or_(held.rank.in_((_DEGRADED, _UNAVAILABLE)), held.read_rank == _UNKNOWN),
         held.reason)).label("reason")).subquery().c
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
        *((sa.and_(failing == 0, counts.unknown > 0, counts[reason] == counts.unknown)
           if reason in _WHY_UNKNOWN else sa.and_(failing > 0, counts[reason] == failing), reason)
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
        those in `state_only` nothing else is told, and one stretch of each track is read however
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
        return {part: PartNow(now.state, absent=now.absent) if part in state_only else now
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
        told = sa.select(known.c.first_ms, known.c.absent, newest).select_from(
            known.outerjoin(newest, sa.true())).order_by(newest.c.at_ms.desc())
        async with self._engine.connect() as conn:
            rows = (await conn.execute(told)).all()
        absent = bool(rows[0].absent)
        if rows[0].first_ms is None:
            return PartPast((), now_ms, now_ms, absent)
        start = max(start, rows[0].first_ms)
        stretches = tuple(
            Stretch(_STATES[r.rank], _reason(r.reason), r.at_ms, r.until_ms)
            for r in rows[:limit] if r.rank is not None)
        if len(rows) > limit:
            start = stretches[-1].from_ms
        return PartPast(stretches, start, now_ms, absent)


def _now(row: Any, start_ms: int) -> PartNow:
    """A state that was already there at `start_ms` began at a time nobody looked for."""
    if row is None:
        return PartNow()
    if row.rank is None:
        return PartNow(recorded_since_ms=row.first_ms, absent=bool(row.absent))
    state = _STATES[row.rank]
    dated = state != "ok" and row.at_ms > start_ms
    return PartNow(state, _reason(row.reason), row.at_ms if dated else None, row.first_ms,
                   bool(row.absent))
