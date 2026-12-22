"""What `source_health` says of each of Nora's own parts, now and over the last days.

One fold, in the database: readings become pieces of one state, a part's tracks are counted
together, and equal neighbours are one stretch. It takes no lock and never reads `detail`."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast, get_args

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.source_health import (
    OUTCOME_REASONS,
    OUTCOME_STATES,
    FaultReason,
    PartNow,
    PartPast,
    PartState,
    RecordedPart,
    Stretch,
)
from nora.infra.sql.schema import SOURCE_HEALTH

_DAY_MS = 86_400_000
#: The furthest back either read goes.
HISTORY_MS = 90 * _DAY_MS
#: A round's accounts are written one after another; one this young may not be whole yet.
_ROUND_SETTLES_MS = 5_000
#: How far before a part's last reading its present state is looked for, the nearest first.
_LOOK_BACK_MS = (_DAY_MS // 8, _DAY_MS, 9 * _DAY_MS, HISTORY_MS)

_STATES: tuple[PartState, ...] = get_args(PartState)
_RANK = {state: rank for rank, state in enumerate(_STATES)}
_OK, _DEGRADED, _UNAVAILABLE, _UNKNOWN = (_RANK[state] for state in _STATES)


def _tracks(parts: Sequence[RecordedPart], *, now_ms: int, edge_ms: int | None = None) -> sa.CTE:
    """The tracks of `parts`, each with its last usable time and how its silence is read."""
    rows: list[tuple[Any, ...]] = []
    for part in parts:
        upto = now_ms - (_ROUND_SETTLES_MS if part.pooled else 0)
        rows += [(len(rows) + n, part.id, track.source, track.scope, part.pooled, part.silence_ms,
                  part.stands_ms, upto, upto if edge_ms is None else min(edge_ms, upto))
                 for n, track in enumerate(part.tracks)]
    return sa.values(
        sa.column("track", sa.Integer), sa.column("part", sa.Text), sa.column("source", sa.Text),
        sa.column("scope", sa.Text), sa.column("pooled", sa.Boolean),
        sa.column("silence_ms", sa.BigInteger), sa.column("stands_ms", sa.BigInteger),
        sa.column("upto", sa.BigInteger), sa.column("edge", sa.BigInteger), name="given",
    ).data(rows).cte("track")


def _lanes(track: sa.CTE) -> sa.CTE:
    """Each track's scopes, found by stepping through the index where the track names none."""
    h = SOURCE_HEALTH.alias("s").c

    def next_scope(source: Any, *after: Any) -> Any:
        return sa.select(sa.func.min(h.scope)).where(h.source == source, *after).scalar_subquery()

    first = sa.select(
        track.c.track, track.c.source, next_scope(track.c.source).label("scope"),
    ).where(track.c.scope.is_(None)).cte("found", recursive=True)
    found = first.union_all(sa.select(
        first.c.track, first.c.source, next_scope(first.c.source, h.scope > first.c.scope),
    ).where(first.c.scope.is_not(None)))
    return sa.union_all(
        sa.select(track.c.track, track.c.source, track.c.scope).where(track.c.scope.is_not(None)),
        sa.select(found).where(found.c.scope.is_not(None)),
    ).cte("lane")


def _counted(h: Any) -> sa.ColumnElement[bool]:
    """Not `cleared`, an operator's act, nor one kind of social read that recovered."""
    return sa.and_(h.outcome != "cleared", ~sa.and_(h.scope != "", h.outcome == "up"))


def _edge(lane: Any, upto: Any, *, last: bool) -> Any:
    """The last, or the first, reading of a lane at or before `upto`."""
    edge = SOURCE_HEALTH.alias("e")
    h = edge.c
    return sa.select(h.at_ms).where(
        h.source == lane.source, h.scope == lane.scope, h.at_ms <= upto, _counted(h),
    ).order_by(h.at_ms.desc() if last else h.at_ms).limit(1).correlate_except(
        edge).scalar_subquery()


def _alone(h: Any) -> Any:
    """What the readings of a track at one moment say, the worst where there are several."""
    rank = sa.case({outcome: _RANK[state] for outcome, state in OUTCOME_STATES.items()},
                   value=h.outcome, else_=_UNKNOWN)
    return sa.func.max(rank)


def _pooled(h: Any) -> Any:
    """What one round over people's accounts says of their source."""
    answered = [outcome for outcome, state in OUTCOME_STATES.items() if state == "ok"]
    return sa.case(
        (sa.func.bool_or(h.outcome.in_(answered)), _OK),
        (sa.func.count().filter(h.outcome == "unavailable") >= 2, _UNAVAILABLE), else_=_UNKNOWN)


def _why(h: Any) -> Any:
    return sa.func.max(sa.case(dict(OUTCOME_REASONS), value=h.outcome))


def _pieces(readings: Any, track: sa.CTE, *, now_ms: int) -> Any:
    """What each track was, a reading holding until the next; only the changes are kept."""
    r, t = readings.c, track.c
    following = sa.func.lead(r.at_ms).over(partition_by=r.track, order_by=r.at_ms)
    read = sa.select(
        r.track, r.at_ms, r.start, r.rank, r.reason, t.silence_ms, t.stands_ms,
        following.label("following"),
    ).select_from(readings.join(track, t.track == r.track)).subquery().c
    # A good reading followed by silence is unknown from there. A fault carries on to the next
    # reading, but the last one says nothing of now once it is too old.
    lasted = sa.func.coalesce(read.following, now_ms) - read.at_ms
    held = sa.select(
        read.track, read.at_ms, read.start, read.reason, sa.case(
            (sa.and_(read.rank == _OK, lasted > read.silence_ms), _UNKNOWN),
            (sa.and_(read.following.is_(None), lasted > read.stands_ms), _UNKNOWN),
            else_=read.rank).label("rank"),
    ).subquery().c
    told = sa.select(held.track, held.at_ms, held.start, held.rank, sa.case(
        (held.rank.in_((_DEGRADED, _UNAVAILABLE)), held.reason)).label("reason")).subquery().c

    def before(value: Any) -> Any:
        return sa.func.lag(value).over(partition_by=told.track, order_by=told.at_ms)

    c = sa.select(*told, before(told.rank).label("rank_before"),
                  before(told.reason).label("reason_before")).subquery().c
    # Clipped last: a clipped time in the window's order would sort every reading again.
    return sa.select(
        sa.func.greatest(c.at_ms, c.start).label("at_ms"), c.rank, c.reason, c.rank_before,
        c.reason_before,
    ).where(sa.or_(
        c.rank.is_distinct_from(c.rank_before), c.reason.is_distinct_from(c.reason_before),
    )).subquery()


def _stretches(pieces: Any) -> Any:
    """What the part was: its tracks counted together, and equal neighbours joined."""
    p = pieces.c

    def running(after: Any, before: Any) -> Any:
        change = sa.case((after, 1), else_=0) - sa.case((before, 1), else_=0)
        return sa.func.sum(change).over(order_by=p.at_ms)

    counts = sa.select(
        p.at_ms, running(sa.true(), p.rank_before.is_not(None)).label("tracks"),
        *(running(p.rank == rank, p.rank_before == rank).label(name) for name, rank in (
            ("unavailable", _UNAVAILABLE), ("degraded", _DEGRADED), ("unknown", _UNKNOWN))),
        *(running(p.reason == reason, p.reason_before == reason).label(reason)
          for reason in OUTCOME_REASONS.values()),
    ).subquery().c
    failing = counts.unavailable + counts.degraded
    # All tracks down is down, some is slow. A reason is given when every failing track gives it.
    states = sa.select(counts.at_ms, sa.case(
        (counts.unavailable == counts.tracks, _UNAVAILABLE), (failing > 0, _DEGRADED),
        (counts.unknown > 0, _UNKNOWN), else_=_OK).label("rank"), sa.case(
        *((sa.and_(failing > 0, counts[reason] == failing), reason)
          for reason in OUTCOME_REASONS.values())).label("reason"),
    ).distinct().subquery()
    s = states.c
    compared = sa.select(
        states, sa.func.lag(s.rank).over(order_by=s.at_ms).label("rank_before"),
        sa.func.lag(s.reason).over(order_by=s.at_ms).label("reason_before"),
    ).subquery().c
    begun = sa.select(compared.at_ms, compared.rank, compared.reason).where(sa.or_(
        compared.rank.is_distinct_from(compared.rank_before),
        compared.reason.is_distinct_from(compared.reason_before),
    )).subquery()
    return sa.select(
        begun, sa.func.lead(begun.c.at_ms).over(order_by=begun.c.at_ms).label("until_ms"),
    ).subquery()


def _reason(value: str | None) -> FaultReason | None:
    return cast("FaultReason | None", value)


def _present(parts: Sequence[RecordedPart], *, now_ms: int) -> Any:
    """Every part's state now, and since when, in one statement."""
    track = _tracks(parts, now_ms=now_ms)
    lane, t = _lanes(track), track.c
    known = sa.select(
        t.part, sa.func.min(_edge(lane.c, t.upto, last=False)).label("first_ms"),
        sa.func.max(_edge(lane.c, t.upto, last=True)).label("last_ms"),
    ).select_from(track.join(lane, lane.c.track == t.track)).group_by(t.part).cte("known")
    # A part is looked at further back only while it is not well and where that began is not found.
    look = sa.values(
        sa.column("step", sa.Integer), sa.column("back_ms", sa.BigInteger), name="given_look",
    ).data(list(enumerate(_LOOK_BACK_MS, start=1))).cte("look")
    seen = sa.select(
        known.c.part, sa.literal(0).label("step"), sa.null().cast(sa.Integer).label("rank"),
        sa.null().cast(sa.Text).label("reason"), sa.null().cast(sa.BigInteger).label("at_ms"),
        known.c.last_ms.is_(None).label("done"),
    ).cte("seen", recursive=True)
    furthest = now_ms - HISTORY_MS
    start = sa.func.greatest(known.c.last_ms - look.c.back_ms, furthest)
    own = lane.alias("own")
    entering = sa.select(sa.func.max(_edge(own.c, sa.func.least(start, t.upto), last=True)).label(
        "at_ms")).where(own.c.track == t.track).correlate_except(own).lateral("entering")
    h = SOURCE_HEALTH.alias("h")
    readings = sa.select(
        t.track, h.c.at_ms, start.label("start"),
        sa.case((t.pooled, _pooled(h.c)), else_=_alone(h.c)).label("rank"),
        _why(h.c).label("reason"),
    ).select_from(
        track.join(entering, sa.true()).join(h, sa.and_(
            h.c.source == t.source, sa.or_(t.scope.is_(None), h.c.scope == t.scope),
            h.c.at_ms >= sa.func.coalesce(entering.c.at_ms, start), h.c.at_ms <= t.upto,
            _counted(h.c),
        ))).where(t.part == seen.c.part).group_by(t.track, t.pooled, h.c.at_ms).correlate(
            seen, look, known).subquery()
    found = _stretches(_pieces(readings, track, now_ms=now_ms))
    latest = sa.select(found.c.rank, found.c.reason, found.c.at_ms).order_by(
        found.c.at_ms.desc()).limit(1).lateral("latest")
    seen = seen.union_all(sa.select(
        seen.c.part, look.c.step, latest.c.rank, latest.c.reason, latest.c.at_ms,
        sa.func.coalesce(sa.or_(latest.c.rank == _OK, latest.c.at_ms > start), False),
    ).select_from(
        seen.join(look, look.c.step == seen.c.step + 1).join(known, known.c.part == seen.c.part)
        .outerjoin(latest, sa.true()),
    ).where(~seen.c.done))
    return sa.select(seen, known.c.first_ms).ext(distinct_on(seen.c.part)).join(
        known, known.c.part == seen.c.part).order_by(seen.c.part, seen.c.step.desc())


class SqlHealthHistory:
    """Reads the record alone: no bridge, collector or other process is asked. A failed read
    raises, so its caller says unavailable."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def present(self, parts: Sequence[RecordedPart], *, now_ms: int) -> dict[str, PartNow]:
        """Each part's present state; one without a record is unknown since nobody knows when."""
        found = dict.fromkeys((part.id for part in parts), PartNow())
        if not parts:
            return found
        async with self._engine.connect() as conn:
            rows = (await conn.execute(_present(parts, now_ms=now_ms))).all()
        for row in rows:
            state = _STATES[_UNKNOWN if row.rank is None else row.rank]
            found[row.part] = PartNow(
                state, _reason(row.reason), None if state == "ok" else row.at_ms, row.first_ms)
        return found

    async def past(
        self, part: RecordedPart, *, since_ms: int, now_ms: int, limit: int,
    ) -> PartPast:
        """The part's stretches that were not well, from `since_ms`, 90 days ago or its first
        record, whichever is latest; with more than `limit`, from the oldest one returned."""
        start = min(max(since_ms, now_ms - HISTORY_MS), now_ms)
        track = _tracks((part,), now_ms=now_ms, edge_ms=start)
        lane, t = _lanes(track), track.c
        edges = sa.select(
            t.track, t.source, t.scope, t.upto,
            sa.func.min(_edge(lane.c, t.upto, last=False)).label("first_ms"),
            sa.func.max(_edge(lane.c, t.edge, last=True)).label("entering_ms"),
        ).select_from(track.join(lane, lane.c.track == t.track)).group_by(
            t.track, t.source, t.scope, t.upto)
        async with self._engine.connect() as raw:
            # One snapshot, so a sweep between the two reads cannot leave time nobody measured.
            conn = await raw.execution_options(isolation_level="REPEATABLE READ")
            known = [row for row in (await conn.execute(edges)).all() if row.first_ms is not None]
            if not known:
                return PartPast((), now_ms, now_ms)
            start = max(start, min(row.first_ms for row in known))
            h = SOURCE_HEALTH.c
            # One scan for every track, by named values, so a whole source is read in parallel.
            mine = [(sa.and_(
                h.source == row.source, *(() if row.scope is None else (h.scope == row.scope,)),
                h.at_ms.between(row.entering_ms or start, row.upto)), row.track) for row in known]
            which = sa.case(*mine).label("track")
            readings = sa.select(
                which, h.at_ms, sa.literal(start, sa.BigInteger).label("start"),
                (_pooled(h) if part.pooled else _alone(h)).label("rank"),
                _why(h).label("reason"),
            ).where(sa.or_(*(own for own, _ in mine)), _counted(h)).group_by(
                which, h.at_ms).subquery()
            found = _stretches(_pieces(readings, track, now_ms=now_ms))
            rows = (await conn.execute(sa.select(found).where(found.c.rank != _OK).order_by(
                found.c.at_ms.desc()).limit(limit + 1))).all()
        stretches = tuple(
            Stretch(_STATES[r.rank], _reason(r.reason), r.at_ms, r.until_ms) for r in rows[:limit])
        if len(rows) > limit:
            start = stretches[-1].from_ms
        return PartPast(stretches, start, now_ms)
