"""Raise presence stimuli for a unit window and fail closed on unreproducible analytics."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.analytics.units import PersonScope
from nora.domain.mobility import CHUNK_GAP_MS, DWELL_CAP_MS, RawFix, Segmenter, Stay, Trip
from nora.domain.presence_events import PresenceEvent, episode_events, is_news
from nora.domain.rollup import stay_from_json
from nora.infra.sql.cognitive_graph_schema import PRESENCE_EVENT
from nora.infra.sql.fix_admission import admitted_fix
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.infra.sql.presence_event_schema import PRESENCE_MEMBER_STATE
from nora.infra.sql.presence_events import (
    cite_episode_events,
    raise_presence_stimulus,
    record_presence_events,
)
from nora.infra.sql.schema import (
    PRESENCE_FIXES,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    ROLLUP_BUILD,
    ROLLUP_FOLD_STATE,
    SOURCE_HEALTH,
)
from nora.infra.sql.source_coverage import collector_readings
from nora.subject.eval_evidence import EvidenceError, current


@asynccontextmanager
async def at_clock(conn: AsyncConnection, at: datetime) -> AsyncIterator[AsyncConnection]:
    """Bind `semantic_clock` on `conn` to `at` for one call and restore the prior value."""
    prev = (
        conn.sync_connection.get_execution_options().get("semantic_clock")
        if conn.sync_connection is not None else None
    )
    await conn.execution_options(semantic_clock=lambda t=at: t)
    try:
        yield conn
    finally:
        await conn.execution_options(semantic_clock=prev)


async def _current_build(conn: AsyncConnection) -> tuple[int, int] | None:
    row = (await conn.execute(
        sa.select(ROLLUP_BUILD.c.id, ROLLUP_BUILD.c.through_ms)
        .where(ROLLUP_BUILD.c.status == "current")
        .order_by(ROLLUP_BUILD.c.id.desc())
        .limit(1)
    )).one_or_none()
    return None if row is None else (int(row.id), int(row.through_ms))


def _row_to_stay(row: Any) -> Stay:
    return Stay(
        subject_id=row.subject_id, person_id=row.person_id, circle_id=row.circle_id,
        started_ts=int(row.started_ts), ended_ts=int(row.ended_ts),
        lat=float(row.lat), lng=float(row.lng), radius_m=float(row.radius_m),
        fix_count=int(row.fix_count), address=row.address, place_id=row.place_id,
    )


def _row_to_trip(row: Any) -> Trip:
    return Trip(
        subject_id=row.subject_id, person_id=row.person_id, circle_id=row.circle_id,
        started_ts=int(row.started_ts), ended_ts=int(row.ended_ts),
        distance_m=float(row.distance_m), avg_speed_kmh=float(row.avg_speed_kmh),
        fix_count=int(row.fix_count), corridor=tuple(row.sequence or ()),
        corridor_id=row.corridor_id,
    )


async def _arrival_seen(
    conn: AsyncConnection, fixes: sa.Select[Any], *, radius_m: float, min_dwell_ms: int,
) -> int | None:
    """When the fold saw that these fixes, the first ones of a stay, were one."""
    segmenter = Segmenter(
        subject_id="", person_id="", circle_id="", radius_m=radius_m,
        min_dwell_ms=min_dwell_ms, min_trip_fixes=2,
    )
    async with conn.stream(fixes) as rows:
        async for row in rows:
            segmenter.add(RawFix(id=row.id, ts=row.ts, lat=row.lat, lng=row.lng))
            if segmenter.open_stay is not None:
                return int(row.seen_ms)
    return None


async def _observation_time(
    conn: AsyncConnection, event: PresenceEvent, *, until_ms: int, episode_end_ts: int,
    radius_m: float, min_dwell_ms: int, person_ids: Sequence[str] = (),
) -> int | None:
    """Return the first instant production's fold observed this boundary, or None if not yet."""
    f = PRESENCE_FIXES.c
    fixes = sa.select(
        f.id, f.ts, f.lat, f.lng, sa.func.greatest(f.ts, f.recorded_at).label("seen_ms"),
    ).where(
        f.person_id.in_({event.person_id, *person_ids}), admitted_fix(),
        graph_visible(PRESENCE_FIXES),
    ).ext(distinct_on(f.ts)).order_by(f.ts, f.recorded_at, f.id)
    if event.kind == "stay_began":
        seen = await _arrival_seen(
            conn, fixes.where(f.ts >= event.episode_ts, f.ts <= episode_end_ts),
            radius_m=radius_m, min_dwell_ms=min_dwell_ms,
        )
        if seen is None:
            raise EvidenceError("presence_event: missing dwell fixes for stay arrival")
        return None if seen > until_ms else seen
    # What followed the episode shows that it ended.
    fixes = fixes.where(f.ts > episode_end_ts, f.recorded_at <= until_ms)
    after = (await conn.execute(fixes.limit(2))).all()
    if after and after[0].ts - episode_end_ts > CHUNK_GAP_MS:
        return int(after[0].seen_ms)
    if event.kind == "stay_ended":  # The second fix elsewhere.
        return int(after[1].seen_ms) if len(after) > 1 else None
    return await _arrival_seen(conn, fixes, radius_m=radius_m, min_dwell_ms=min_dwell_ms)


@dataclass(frozen=True, slots=True)
class PresenceMark:
    count: int
    not_replayed: bool = False


async def _circle_collection_started(
    conn: AsyncConnection, circle_id: str, *, until_ms: int, until: datetime,
) -> bool:
    """True when both collector polls and member-state collection had started by `until`."""
    h, m = SOURCE_HEALTH.c, PRESENCE_MEMBER_STATE.c
    has_poll = await conn.scalar(sa.select(sa.exists().where(
        h.source == "presence", h.event == "poll", h.scope == circle_id,
        h.at_ms <= until_ms, h.recorded_at <= until,
        collector_readings(),
    )))
    if not has_poll:
        return False
    return bool(await conn.scalar(sa.select(sa.exists().where(
        m.circle_id == circle_id,
        m.at_ms <= until_ms, m.recorded_at <= until,
    ))))


async def _episode_floors(
    conn: AsyncConnection, *, build_id: int, since_ms: int,
) -> dict[str, int]:
    """For each person, the end of the last stay the fold had seen end by `since_ms`."""
    f, s = PRESENCE_FIXES.c, PRESENCE_STAYS.c
    known = sa.select(
        f.person_id, f.ts,
        sa.func.max(f.ts).over(partition_by=f.person_id).label("newest"),
    ).where(
        admitted_fix(), graph_visible(PRESENCE_FIXES), f.ts <= since_ms, f.recorded_at <= since_ms,
    ).subquery().c
    # Two later fixes end a stay, and all that came before it was seen before it.
    last = sa.select(
        known.person_id, sa.func.max(known.ts).label("ts"),
    ).where(known.ts < known.newest).group_by(known.person_id).subquery().c
    rows = (await conn.execute(sa.select(
        s.person_id, sa.func.max(s.ended_ts).label("floor"),
    ).where(
        s.build_id == build_id, s.state == "live", graph_visible(PRESENCE_STAYS),
        s.person_id == last.person_id, s.ended_ts < last.ts,
    ).group_by(s.person_id))).all()
    return {row.person_id: int(row.floor) for row in rows}


async def _load_unit_episodes(
    conn: AsyncConnection, *, build_id: int, unit: str, members: Sequence[str],
    since_ms: int, until_ms: int, min_dwell_ms: int,
) -> tuple[dict[str, list[Stay]], dict[str, list[Trip]], dict[str, Stay]]:
    stays_by: dict[str, list[Stay]] = defaultdict(list)
    trips_by: dict[str, list[Trip]] = defaultdict(list)
    open_by: dict[str, Stay] = {}
    floors = await _episode_floors(conn, build_id=build_id, since_ms=since_ms)
    lowest = min(floors.values(), default=0)
    known = list(floors)  # Everybody else's episodes are all still to be seen.
    s, t = PRESENCE_STAYS.c, PRESENCE_TRIPS.c
    stay_rows = (await conn.execute(sa.select(PRESENCE_STAYS).where(
        s.build_id == build_id, s.unit == unit, s.state == "live",
        graph_visible(PRESENCE_STAYS),
        s.started_ts <= until_ms,
        sa.or_(s.ended_ts >= lowest, s.person_id.not_in(known)),
    ).order_by(s.subject_id, s.started_ts, s.id))).all()
    for row in stay_rows:
        if row.ended_ts < floors.get(row.person_id, 0):
            continue
        stays_by[row.subject_id].append(_row_to_stay(row))
    trip_rows = (await conn.execute(sa.select(PRESENCE_TRIPS).where(
        t.build_id == build_id, t.unit == unit, t.state == "live",
        graph_visible(PRESENCE_TRIPS),
        t.started_ts <= until_ms,
        sa.or_(t.ended_ts >= lowest, t.person_id.not_in(known)),
    ).order_by(t.subject_id, t.started_ts, t.id))).all()
    for row in trip_rows:
        if row.ended_ts < floors.get(row.person_id, 0):
            continue
        trips_by[row.subject_id].append(_row_to_trip(row))
    if members:
        f = ROLLUP_FOLD_STATE.c
        folds = (await conn.execute(sa.select(f.subject_id, f.open_stay).where(
            f.build_id == build_id, f.subject_id.in_(list(members)),
            f.open_stay.is_not(None),
        ))).all()
        for row in folds:
            stay = stay_from_json(row.open_stay)
            if (
                stay is not None
                and stay.started_ts <= until_ms
                and stay.ended_ts - stay.started_ts >= min_dwell_ms
            ):
                open_by[row.subject_id] = stay
    return stays_by, trips_by, open_by


async def _record_or_restimulate(
    conn: AsyncConnection, registration: SqlItemRegistration, event: PresenceEvent, *,
    unit: str, observed_ms: int, gap_ms: int,
) -> bool:
    e = PRESENCE_EVENT.c
    observed_at = datetime.fromtimestamp(observed_ms / 1000, UTC)
    existing = (await conn.execute(sa.select(
        e.graph_id, e.source_healthy,
    ).where(
        e.unit == unit, e.subject_id == event.subject_id,
        e.event == event.kind, e.episode_ts == event.episode_ts,
    ))).one_or_none()
    news = is_news(event, observed_ms=observed_ms)
    if existing is not None:
        if existing.source_healthy and news:
            return await raise_presence_stimulus(
                conn, unit=unit, graph_id=existing.graph_id, at=observed_at,
                subject_id=event.subject_id, kind=event.kind, emission=registration.emission,
            )
        return False
    async with at_clock(conn, observed_at) as clocked:
        await record_presence_events(
            clocked, registration, (event,),
            observed_ms=observed_ms, gap_ms=gap_ms, stimulate=True,
            eligible_ms=observed_ms,
        )
    healthy = await conn.scalar(sa.select(e.source_healthy).where(
        e.unit == unit, e.subject_id == event.subject_id,
        e.event == event.kind, e.episode_ts == event.episode_ts,
    ))
    return news and bool(healthy) and registration.emission.stimulates(
        PRESENCE_EVENT.name, event_kind=event.kind,
    )


async def mark_presence_events(
    conn: AsyncConnection, registration: SqlItemRegistration, *,
    unit: str, members: Sequence[str], since_ms: int, until_ms: int,
    gap_ms: int, radius_m: float, min_dwell_ms: int,
    people: Mapping[str, PersonScope] | None = None,
    until: datetime | None = None,
) -> PresenceMark:
    """Record and stimulate presence boundaries observed in `(since_ms, until_ms]`."""
    until_at = until if until is not None else datetime.fromtimestamp(until_ms / 1000, UTC)
    circle_ready: dict[str, bool] = {}

    async def ready(circle_id: str) -> bool:
        if circle_id not in circle_ready:
            circle_ready[circle_id] = await _circle_collection_started(
                conn, circle_id, until_ms=until_ms, until=until_at,
            )
        return circle_ready[circle_id]

    skipped = False

    def record_skipped() -> None:
        nonlocal skipped
        if not skipped:
            skipped = True
            if (evidence := current()) is not None:
                evidence.record("window.not_replayed", not_replayed=["presence_event"])

    if people is not None:
        for member in members:
            if (scope := people.get(member)) is None:
                continue
            for circle_id in scope.circles:
                if not await ready(circle_id):
                    record_skipped()
    build = await _current_build(conn)
    if build is None:
        has_any = await conn.scalar(sa.select(sa.exists().where(
            PRESENCE_STAYS.c.unit == unit,
            PRESENCE_STAYS.c.started_ts <= until_ms,
            PRESENCE_STAYS.c.ended_ts >= since_ms - DWELL_CAP_MS,
        )))
        if has_any:
            raise EvidenceError("presence_event: current rollup build unavailable")
        return PresenceMark(0, not_replayed=skipped)
    build_id, _ = build
    stays_by, trips_by, open_by = await _load_unit_episodes(
        conn, build_id=build_id, unit=unit, members=members,
        since_ms=since_ms, until_ms=until_ms, min_dwell_ms=min_dwell_ms,
    )
    subjects = sorted(set(stays_by) | set(trips_by) | set(open_by))
    count = 0
    for subject_id in subjects:
        stays = stays_by.get(subject_id, [])
        trips = trips_by.get(subject_id, [])
        open_stay = open_by.get(subject_id)
        stay_ends = {st.started_ts: st.ended_ts for st in stays}
        if open_stay is not None:
            stay_ends.setdefault(open_stay.started_ts, open_stay.ended_ts)
        trip_ends = {tr.started_ts: tr.ended_ts for tr in trips}
        cited_stays: set[int] = set()
        cited_trips: set[int] = set()
        for event in episode_events(stays, trips, open_stay):
            if event.at_ts > until_ms:
                continue
            if not await ready(event.circle_id):
                record_skipped()
                continue
            ends = stay_ends if event.kind.startswith("stay_") else trip_ends
            scope = people.get(subject_id) if people is not None else None
            observed_ms = await _observation_time(
                conn, event, until_ms=until_ms, episode_end_ts=ends[event.episode_ts],
                radius_m=radius_m, min_dwell_ms=min_dwell_ms,
                person_ids=scope.former_ids if scope is not None else (),
            )
            if observed_ms is None or not (since_ms < observed_ms <= until_ms):
                continue
            (cited_stays if event.kind.startswith("stay_") else cited_trips).add(event.episode_ts)
            if await _record_or_restimulate(
                conn, registration, event, unit=unit, observed_ms=observed_ms, gap_ms=gap_ms,
            ):
                count += 1
        if cited_stays:
            await cite_episode_events(
                conn, PRESENCE_STAYS, build=build_id, subject=subject_id,
                starts=cited_stays,
            )
        if cited_trips:
            await cite_episode_events(
                conn, PRESENCE_TRIPS, build=build_id, subject=subject_id,
                starts=cited_trips,
            )
    return PresenceMark(count=count, not_replayed=skipped)
