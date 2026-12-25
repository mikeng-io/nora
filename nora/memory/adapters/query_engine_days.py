"""Past days for the portal's map: stays and trips of the current build, each with what one
location circle's own positions saw of it, and the lines of trips.

The map read mints the targets from who may see whom; a statement opens no person, circle or
unit that they do not name, and none is written per stay (location/README.md «The map read»).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, distinct_on
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.mobility import DWELL_CAP_MS, Stay
from nora.domain.past_days import (
    Episodes,
    EpisodeTarget,
    Interval,
    Readings,
    StayRow,
    TripRow,
    TripTime,
)
from nora.domain.presence import PresenceFix, WireState
from nora.domain.rollup import stay_from_json
from nora.infra.sql.aggregate_revocations import aggregate_unavailable, build_needs_rebuild
from nora.infra.sql.engine import reading
from nora.infra.sql.fix_admission import admitted_fix
from nora.infra.sql.graph_revocations import graph_visible, visible_unregistered_row
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.presence_event_schema import PRESENCE_MEMBER_STATE
from nora.infra.sql.schema import (
    PRESENCE_DERIVED_PLACES,
    PRESENCE_FIXES,
    PRESENCE_PLACES,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    ROLLUP_FOLD_STATE,
    SOURCE_HEALTH,
)
from nora.infra.sql.source_coverage import collector_readings

#: How far from a known place's centre a stay still in progress is at it, at the least.
_AT_PLACE_M = 150.0
#: More than any window's: past it the answer would be partial, so there is none.
_MOST_ROWS = 20_000
# ponytail: a day of ten people, each four hours on the way at a position every three seconds.
_MOST_POINTS = 50_000


class SqlPastDays:
    """`PastDayStore` over the current build."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._reads = reading(engine)

    async def episodes(
        self, targets: Sequence[EpisodeTarget], from_ms: int, to_ms: int, *, trips: bool = True,
    ) -> Episodes:
        if not targets:
            return Episodes((), (), {})
        async with self._reads.connect() as conn:
            folds = await _folds(conn, targets)
            reached: dict[str, int] = {}
            for fold in folds:
                if fold.logical_now_ms is not None:
                    reached[fold.person_id] = max(
                        reached.get(fold.person_id, 0), fold.logical_now_ms)
            build = next((fold.build for fold in folds if fold.build is not None), None)
            if build is None:
                return Episodes((), (), {})
            ongoing = [
                (fold, stay) for fold in folds
                if (stay := stay_from_json(fold.open_stay)) is not None
                and stay.started_ts < to_ms and stay.ended_ts > from_ms
            ]
            rows = (await conn.execute(_episodes(
                targets, build, from_ms, to_ms, ongoing, trips=trips))).all()
        if len(rows) > _MOST_ROWS:
            raise RuntimeError("too many episodes in one window")
        return Episodes(
            stays=tuple(_stay(r) for r in rows if r.trip is None),
            trips=tuple(TripRow(**_common(r), id=r.trip) for r in rows if r.trip is not None),
            reached=reached,
        )

    async def readings(
        self, targets: Sequence[EpisodeTarget], from_ms: int, to_ms: int, *, now_ms: int,
        poll_gap_ms: int, seen_from: Mapping[str, int] | None = None,
    ) -> Readings:
        states: dict[tuple[str, str], list[tuple[int, int, WireState]]] = {}
        polled: dict[str, list[Interval]] = {}
        seen: dict[tuple[str, str, str], list[Interval]] = {}
        if targets:
            async with self._reads.connect() as conn:
                rows = (await conn.execute(_recorded(
                    targets, from_ms, to_ms, poll_gap_ms, {
                        t.person_id: from_ms - DWELL_CAP_MS for t in targets
                    } if seen_from is None else seen_from))).all()
            for r in rows:
                if r.state is not None:
                    states.setdefault((r.person_id, r.circle_id), []).append(
                        (r.from_ms, r.to_ms, WireState(r.state)))
                elif r.person_id is not None:
                    seen.setdefault((r.person_id, r.circle_id, r.unit), []).append(
                        (r.from_ms, r.to_ms))
                else:
                    # A circle read just now is being read: the next reading is still to come.
                    end = now_ms + 1 if now_ms - r.to_ms <= poll_gap_ms else r.to_ms
                    polled.setdefault(r.circle_id, []).append((r.from_ms, end))
        return Readings(
            states={k: tuple((at, state) for at, _, state in sorted(v))
                    for k, v in states.items()},
            polled={k: tuple(sorted(v)) for k, v in polled.items()},
            seen={k: tuple(sorted(v)) for k, v in seen.items()},
        )

    async def trip(self, trip_id: str) -> tuple[str, int, int] | None:
        async with self._reads.connect() as conn:
            row = (await conn.execute(_trip(trip_id))).first()
        return None if row is None else (row.subject_id, row.started_ts, row.ended_ts)

    async def lines(self, trips: Sequence[TripTime]) -> dict[str, tuple[PresenceFix, ...]]:
        if not trips:
            return {}
        async with self._reads.connect() as conn:
            rows = (await conn.execute(_lines(trips))).all()
        if len(rows) > _MOST_POINTS:
            raise RuntimeError("too many positions in one answer")
        lines: dict[str, list[PresenceFix]] = {}
        for r in rows:
            lines.setdefault(r.trip_id, []).append(PresenceFix(
                circle_id=r.circle_id, person_id=r.person_id, ts=r.ts, lat=r.lat, lng=r.lng,
                accuracy_m=r.accuracy_m, wire_state=WireState(r.wire_state),
                recorded_at=r.recorded_at))
        return {trip: tuple(line) for trip, line in lines.items()}


def _columns(name: str, columns: Sequence[tuple[str, Any, list[Any]]]) -> Any:
    """Rows given as one array per column, so that a statement is the same for any number."""
    return sa.func.unnest(*(
        sa.cast(sa.bindparam(f"{name}_{column}", values, type_=ARRAY(kind)), ARRAY(kind))
        for column, kind, values in columns
    )).table_valued(*(sa.column(column, kind) for column, kind, _ in columns)).render_derived(
        name=name)


def _asked(name: str, targets: Sequence[EpisodeTarget]) -> Any:
    rows = [(t.person_id, subject, t.circle_id, t.unit) for t in targets for subject in
            t.subject_ids]
    return _columns(name, [
        (column, sa.Text, [row[i] for row in rows])
        for i, column in enumerate(("person_id", "subject_id", "circle_id", "unit"))
    ])


async def _folds(conn: AsyncConnection, targets: Sequence[EpisodeTarget]) -> Sequence[Any]:
    """Per target: its build, how far it is computed, and any stay in progress."""
    asked, fold = _asked("asked", targets), ROLLUP_FOLD_STATE.c
    return (await conn.execute(sa.select(
        asked.c.person_id, asked.c.subject_id, asked.c.circle_id, asked.c.unit,
        current_build_id().label("build"), fold.logical_now_ms, fold.open_stay,
        # Nothing marks a stay in progress alone, so it waits with its whole build.
        build_needs_rebuild(current_build_id()).label("held"),
    ).select_from(asked.outerjoin(ROLLUP_FOLD_STATE, sa.and_(
        fold.build_id == current_build_id(), fold.subject_id == asked.c.subject_id,
    ))))).all()


def _computed(table: sa.Table, asked: Any, build: int, lo: int, hi: int) -> sa.Select[Any]:
    row = table.c
    stay = table is PRESENCE_STAYS
    nothing = sa.cast(sa.null(), sa.Float)
    # The last to begin before the window may reach into it, and none before that one can.
    earlier = table.alias("earlier")
    first = sa.select(earlier.c.started_ts).where(
        earlier.c.build_id == build, earlier.c.subject_id == asked.c.subject_id,
        earlier.c.unit == asked.c.unit, earlier.c.state == "live", earlier.c.started_ts <= lo,
    ).order_by(earlier.c.started_ts.desc()).limit(1).correlate(asked).scalar_subquery()
    return sa.select(
        asked.c.person_id, asked.c.subject_id, asked.c.circle_id, asked.c.unit,
        row.started_ts, row.ended_ts,
        *((row.lat, row.lng, row.radius_m) if stay else
          (nothing.label("lat"), nothing.label("lng"), nothing.label("radius_m"))),
        (row.place_id if stay else sa.cast(sa.null(), sa.Integer)).label("place_id"),
        (sa.cast(sa.null(), sa.Text) if stay else row.graph_id).label("trip"),
        aggregate_unavailable(table).label("held"), sa.false().label("ongoing"),
    ).select_from(asked.join(table, sa.and_(
        row.build_id == build, row.subject_id == asked.c.subject_id, row.unit == asked.c.unit,
        row.started_ts >= sa.func.coalesce(first, lo),
    ))).where(
        row.state == "live", row.graph_id.is_not(None), row.started_ts < hi, row.ended_ts > lo,
        graph_visible(table),
    )


def _ongoing(found: Sequence[tuple[Any, Stay]]) -> sa.Select[Any]:
    given = _columns("given", [
        *((column, sa.Text, [getattr(fold, column) for fold, _ in found])
          for column in ("person_id", "subject_id", "circle_id", "unit")),
        *((column, sa.BigInteger, [getattr(stay, column) for _, stay in found])
          for column in ("started_ts", "ended_ts")),
        *((column, sa.Float, [getattr(stay, column) for _, stay in found])
          for column in ("lat", "lng", "radius_m")),
        ("held", sa.Boolean, [bool(fold.held) for fold, _ in found]),
    ])
    c = given.c
    return sa.select(
        c.person_id, c.subject_id, c.circle_id, c.unit, c.started_ts, c.ended_ts, c.lat, c.lng,
        c.radius_m, sa.cast(sa.null(), sa.Integer).label("place_id"),
        sa.cast(sa.null(), sa.Text).label("trip"), c.held,
        sa.true().label("ongoing"),
    )


def _episodes(
    targets: Sequence[EpisodeTarget], build: int, lo: int, hi: int,
    ongoing: Sequence[tuple[Any, Stay]], *, trips: bool,
) -> sa.Select[Any]:
    asked = _asked("asked", targets)
    found = sa.union_all(
        _computed(PRESENCE_STAYS, asked, build, lo, hi),
        *([_computed(PRESENCE_TRIPS, asked, build, lo, hi)] if trips else []),
        _ongoing(ongoing),
    ).cte("found")
    f, saved = found.c, PRESENCE_PLACES.c
    seen, place = _seen(found, _asked("family", targets)), _place(found, build)
    return sa.select(
        found, seen.c.seen_from, seen.c.seen_to, place.c.source_kind, place.c.label,
        place.c.saved_place_id, saved.name.label("saved_name"),
    ).select_from(
        found.join(seen, sa.true()).outerjoin(place, sa.true()).outerjoin(
            PRESENCE_PLACES, sa.and_(
                saved.circle_id == f.circle_id, saved.place_id == place.c.saved_place_id,
                saved.unit == f.unit, saved.state == "live", graph_visible(PRESENCE_PLACES),
            )),
    ).order_by(f.person_id, f.started_ts, f.circle_id, f.unit).limit(_MOST_ROWS + 1)


def _seen(found: Any, family: Any) -> Any:
    """The circle's own first and last position in an episode, under any of the person's ids."""
    fix, row = PRESENCE_FIXES.c, found.c

    def end(order: Any) -> Any:
        return sa.select(fix.ts).where(
            fix.circle_id == row.circle_id, fix.person_id == family.c.subject_id,
            fix.unit == row.unit, fix.ts.between(row.started_ts, row.ended_ts),
            admitted_fix(), graph_visible(PRESENCE_FIXES),
        ).order_by(order).limit(1).correlate(found, family).scalar_subquery()

    return sa.select(
        sa.func.min(end(fix.ts.asc())).label("seen_from"),
        sa.func.max(end(fix.ts.desc())).label("seen_to"),
    ).select_from(family).where(
        family.c.person_id == row.person_id, family.c.circle_id == row.circle_id,
        family.c.unit == row.unit,
    ).correlate(found).lateral("seen")


def _place(found: Any, build: int) -> Any:
    """The place a stay is linked to, or for one in progress the nearest that reaches it."""
    place, row = PRESENCE_DERIVED_PLACES.c, found.c
    # Flat over the few hundred metres in question.
    away = 111_320.0 * sa.func.sqrt(
        sa.func.power(place.lat - row.lat, 2)
        + sa.func.power((place.lng - row.lng) * sa.func.cos(sa.func.radians(row.lat)), 2))
    return sa.select(place.source_kind, place.label, place.saved_place_id).where(
        place.build_id == build, place.subject_id == row.subject_id, place.unit == row.unit,
        place.state == "live", graph_visible(PRESENCE_DERIVED_PLACES),
        ~aggregate_unavailable(PRESENCE_DERIVED_PLACES),
        sa.or_(place.id == row.place_id,
               sa.and_(row.ongoing, away <= sa.func.greatest(place.radius_m, _AT_PLACE_M))),
    ).order_by(away, place.id).limit(1).correlate(found).lateral("place")


def _recorded(
    targets: Sequence[EpisodeTarget], lo: int, hi: int, poll_gap_ms: int,
    seen_from: Mapping[str, int],
) -> sa.CompoundSelect[Any]:
    """`Readings` as rows: a change of sharing has its `state`, with its order in `to_ms`."""
    asked = _asked("asked", targets)
    state, fix = PRESENCE_MEMBER_STATE.c, PRESENCE_FIXES.c
    nobody = sa.cast(sa.null(), sa.Text)
    who = sa.select(
        asked.c.person_id, asked.c.subject_id, asked.c.circle_id).distinct().subquery("who")
    before = PRESENCE_MEMBER_STATE.alias("before")
    in_force = sa.select(sa.func.max(before.c.at_ms)).where(
        before.c.circle_id == who.c.circle_id, before.c.person_id == who.c.subject_id,
        before.c.at_ms <= lo).correlate(who).scalar_subquery()
    changes = sa.select(
        who.c.person_id, state.circle_id, nobody.label("unit"), state.state,
        state.at_ms.label("from_ms"), state.id.label("to_ms"),
    ).select_from(who.join(PRESENCE_MEMBER_STATE, sa.and_(
        state.circle_id == who.c.circle_id, state.person_id == who.c.subject_id,
        state.at_ms >= sa.func.coalesce(in_force, lo), state.at_ms < hi)))
    polls = _polls(
        sorted({t.circle_id for t in targets}), lo - poll_gap_ms, hi + poll_gap_ms, poll_gap_ms)
    named = [t for t in targets if t.person_id in seen_from]
    whose = _columns("whose", [
        *((column, sa.Text, [getattr(t, column) for t in named for _ in t.subject_ids])
          for column in ("person_id", "circle_id", "unit")),
        ("subject_id", sa.Text, [subject for t in named for subject in t.subject_ids]),
        ("first", sa.BigInteger, [seen_from[t.person_id] for t in named for _ in t.subject_ids]),
    ])
    # A position has no graph id, so this is all its visibility, asked once and not of each row.
    # The offset keeps every person's read on the index, however little the planner expects.
    received = sa.select(fix.ts.label("at")).where(
        fix.circle_id == whose.c.circle_id, fix.person_id == whose.c.subject_id,
        fix.unit == whose.c.unit, fix.ts.between(whose.c.first, hi + DWELL_CAP_MS),
        admitted_fix(), visible_unregistered_row(PRESENCE_FIXES),
    ).offset(0).correlate(whose).lateral("received")
    positions = sa.select(
        whose.c.person_id, whose.c.circle_id, whose.c.unit, received.c.at,
    ).select_from(whose.join(received, sa.true()))
    return sa.union_all(changes, _joined(polls, poll_gap_ms), _joined(
        positions, DWELL_CAP_MS, _seen_elsewhere(_asked("family", targets))))


def _polls(circles: Sequence[str], lo: int, hi: int, gap_ms: int) -> sa.Select[Any]:
    """Of each circle's good polls enough to tell the gaps between them."""
    # After one comes the last within the gap, or else the first beyond it: some 3,000 of the
    # 300,000 a month holds.
    health = SOURCE_HEALTH.c

    def poll(circle: Any, order: Any, *when: sa.ColumnElement[bool]) -> Any:
        return sa.select(health.at_ms).where(
            health.source == "presence", health.scope == circle, health.event == "poll",
            health.outcome == "ok", collector_readings(), *when,
        ).order_by(order).limit(1).scalar_subquery()

    asked = _columns("polled", [("circle_id", sa.Text, list(circles))]).c.circle_id
    first, last = health.at_ms.asc(), health.at_ms.desc()
    step = sa.select(
        asked, poll(asked, first, health.at_ms.between(lo, hi)).label("at"),
    ).cte("step", recursive=True)
    at, circle = step.c.at, step.c.circle_id
    step = step.union_all(sa.select(circle, sa.func.coalesce(
        poll(circle, last, health.at_ms > at, health.at_ms <= sa.func.least(at + gap_ms, hi)),
        poll(circle, first, health.at_ms > at + gap_ms, health.at_ms <= hi),
    )).where(at.is_not(None)))
    nobody = sa.cast(sa.null(), sa.Text)
    return sa.select(
        nobody.label("person_id"), step.c.circle_id, nobody.label("unit"), step.c.at,
    ).where(step.c.at.is_not(None))


def _seen_elsewhere(family: Any) -> Callable[[Any], sa.ColumnElement[bool]]:
    """Whether another circle received a position of a person in a quiet of one circle."""
    fix, following = PRESENCE_FIXES.c, PRESENCE_FIXES.alias("following").c
    # Each circle once, by the index that begins with it.
    circle = sa.select(sa.func.min(fix.circle_id).label("id")).cte("circle", recursive=True)
    circle = circle.union_all(sa.select(
        sa.select(sa.func.min(following.circle_id)).where(
            following.circle_id > circle.c.id).scalar_subquery(),
    ).where(circle.c.id.is_not(None)))

    def inside(quiet: Any) -> sa.ColumnElement[bool]:
        return sa.exists().where(
            family.c.person_id == quiet.person_id, circle.c.id != quiet.circle_id,
            fix.circle_id == circle.c.id, fix.person_id == family.c.subject_id,
            fix.ts > quiet.before, fix.ts < quiet.at, admitted_fix(),
            graph_visible(PRESENCE_FIXES))

    return inside


def _joined(
    moments: sa.Select[Any], gap_ms: int,
    parts: Callable[[Any], sa.ColumnElement[bool]] = lambda _: sa.true(),
) -> sa.Select[Any]:
    """Each key's moments as intervals, parted by a gap over `gap_ms` of which `parts` holds."""
    given = moments.subquery().c
    key = (given.person_id, given.circle_id, given.unit)
    m = sa.select(*key, given.at, sa.func.lag(given.at).over(
        partition_by=key, order_by=given.at).label("before")).subquery().c
    key = (m.person_id, m.circle_id, m.unit)
    parted = sa.case(
        (m.before.is_(None), 1), (m.at - m.before <= gap_ms, 0), (parts(m), 1), else_=0)
    marked = sa.select(*key, m.at, parted.label("parted")).subquery().c
    key = (marked.person_id, marked.circle_id, marked.unit)
    numbered = sa.select(*key, marked.at, sa.func.sum(marked.parted).over(
        partition_by=key, order_by=marked.at).label("part")).subquery().c
    key = (numbered.person_id, numbered.circle_id, numbered.unit)
    return sa.select(
        *key, sa.cast(sa.null(), sa.Text).label("state"), sa.func.min(numbered.at),
        sa.func.max(numbered.at)).group_by(*key, numbered.part)


def _trip(trip_id: str) -> sa.Select[Any]:
    trip = PRESENCE_TRIPS.c
    return sa.select(trip.subject_id, trip.started_ts, trip.ended_ts).where(
        trip.graph_id == trip_id, trip.build_id == current_build_id(), trip.state == "live",
        graph_visible(PRESENCE_TRIPS),
    ).limit(1)


def _lines(trips: Sequence[TripTime]) -> sa.Select[Any]:
    rows = [(t.trip_id, subject, t.target.circle_id, t.target.unit, t.from_ms, t.to_ms)
            for t in trips for subject in t.target.subject_ids]
    names = ("trip_id", "subject_id", "circle_id", "unit", "from_ms", "to_ms")
    asked = _columns("asked", [
        (name, sa.BigInteger if name.endswith("_ms") else sa.Text, [row[i] for row in rows])
        for i, name in enumerate(names)])
    fix = PRESENCE_FIXES.c
    return sa.select(
        asked.c.trip_id, fix.circle_id, fix.person_id, fix.ts, fix.lat, fix.lng, fix.accuracy_m,
        fix.wire_state, fix.recorded_at,
    ).ext(distinct_on(asked.c.trip_id, fix.ts)).select_from(asked.join(PRESENCE_FIXES, sa.and_(
        fix.circle_id == asked.c.circle_id, fix.person_id == asked.c.subject_id,
        fix.unit == asked.c.unit, fix.ts.between(asked.c.from_ms, asked.c.to_ms),
    ))).where(admitted_fix(), graph_visible(PRESENCE_FIXES)).order_by(
        asked.c.trip_id, fix.ts, fix.id).limit(_MOST_POINTS + 1)


def _common(row: Any) -> dict[str, Any]:
    return {
        "person_id": row.person_id, "circle_id": row.circle_id, "unit": row.unit,
        "started_ms": row.started_ts, "ended_ms": row.ended_ts, "seen_from": row.seen_from,
        "seen_to": row.seen_to, "held": row.held,
    }


def _stay(row: Any) -> StayRow:
    mine = row.saved_name is not None
    return StayRow(
        **_common(row), lat=row.lat, lng=row.lng, radius_m=row.radius_m,
        home=row.source_kind == "home", saved_id=row.saved_place_id if mine else None,
        saved_name=row.saved_name,
        street=row.label if row.saved_place_id is None else None, ongoing=row.ongoing,
    )
