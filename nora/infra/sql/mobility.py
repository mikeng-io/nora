"""Bind writers to a Rollup build. Unbound readers follow the current pointer so publication
switches all derived reads together.
"""

from __future__ import annotations

import time
from collections.abc import Collection, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.mobility import (
    DerivedPlace,
    RawFix,
    Stay,
    TaggedPlace,
    Trip,
    hour_of_week_bins,
)
from nora.domain.rollup import (
    EventPosition,
    FixEvent,
    FoldState,
    NoRollupBuildError,
    StoredCorridor,
    stay_from_json,
)
from nora.infra.sql.aggregate_revocations import aggregate_unavailable, held_mobility_overlap
from nora.infra.sql.aggregate_writes import AggregateWrites
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import reading
from nora.infra.sql.fix_admission import admitted_fix
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.infra.sql.mobility_writes import MobilityWrites
from nora.infra.sql.schema import (
    PRESENCE_CORRIDORS,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_FIXES,
    PRESENCE_PLACES,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    ROLLUP_BUILD,
    ROLLUP_FOLD_STATE,
    SOURCE_HEALTH,
)
from nora.infra.sql.source_coverage import collector_readings

# The web consumer is deliberately bounded independently of the rollup's
# batch sizes.  These are the same operational limits as the portal's history
# endpoint: a 90-day dashboard window and at most 5,000 derived rows.
_MAX_ANALYTICS_WINDOW_MS = 90 * 24 * 60 * 60 * 1000
_MAX_ANALYTICS_POINTS = 5_000
_MAX_ANALYTICS_PLACES = 100
_ANALYTICS_TZ_NAME = "Asia/Hong_Kong"

def current_build_id() -> sa.ScalarSelect[Any]:
    """The pointer: the one `current` build's id (NULL when there is none,
    and then every unbound read answers empty)."""
    return (
        sa.select(ROLLUP_BUILD.c.id)
        .where(ROLLUP_BUILD.c.status == "current")
        .scalar_subquery()
    )


def _trip_from_row(r: Any) -> Trip:
    """Decode nullable JSON road sequences into immutable trip corridors."""
    return Trip(
        subject_id=r.subject_id, person_id=r.person_id, circle_id=r.circle_id,
        started_ts=r.started_ts, ended_ts=r.ended_ts,
        distance_m=r.distance_m, avg_speed_kmh=r.avg_speed_kmh,
        fix_count=r.fix_count,
        corridor=tuple(r.sequence) if r.sequence else (),
        corridor_id=r.corridor_id,
    )


def _place_from_row(r: Any) -> DerivedPlace:
    return DerivedPlace(
        id=r.id, subject_id=r.subject_id, circle_id=r.circle_id,
        lat=r.lat, lng=r.lng, radius_m=r.radius_m, kind=r.source_kind,
        confidence=r.place_confidence, label=r.label,
        saved_place_id=r.saved_place_id,
        first_seen_ts=r.first_seen_ts, last_seen_ts=r.last_seen_ts,
    )


def _state_from_row(r: Any) -> FoldState:
    return FoldState(
        position=EventPosition(r.pos_recorded_ms, r.pos_id),
        logical_now_ms=r.logical_now_ms, frontier_ts=r.frontier_ts,
        window_ids=tuple(r.window_fix_ids or ()), tags_sha256=r.tags_sha256,
        open_stay=stay_from_json(r.open_stay), late_fixes=r.late_fixes,
    )


def _ms(column: Any) -> Any:
    """A timestamptz as epoch milliseconds (floor), the fold's position unit."""
    return sa.cast(sa.func.floor(sa.extract("epoch", column) * 1000), sa.BigInteger)


#: Where there is no audience one unit's copy is read, the same of all four: the first of these
#: that has any of the subject says which.
_COPIED = (PRESENCE_STAYS, PRESENCE_TRIPS, PRESENCE_DERIVED_PLACES, PRESENCE_CORRIDORS)


class _ReadFrom(NamedTuple):
    """The build, whether rows of no unit count for the audience, and, where there is none, whom
    is read about and which units they are in now; None for units nobody can say."""

    build: Any
    legacy: bool
    subject: str | None = None
    units: Collection[str] | None = None


class SqlMobilityStore(MobilityWrites):
    def __init__(
        self,
        engine: AsyncEngine,
        *,
        metrics: Any = None,
        build_id: int | None = None,
        registration: SqlItemRegistration | None = None,
        audience_unit: str | None = None,
        presence_gap_ms: int = 900_000,
        raise_stimuli: bool = True,
    ) -> None:
        self._engine, self._reads = engine, reading(engine)
        self._metrics = metrics
        self._build_id = build_id
        self._audience_unit = audience_unit
        self._aggregates = AggregateWrites(SqlCognitiveGraph(engine), registration)
        self._presence_gap_ms = presence_gap_ms
        self._raise_stimuli = raise_stimuli

    def scoped(self, build_id: int, *, raise_stimuli: bool = True) -> SqlMobilityStore:
        """Bind a writer to one build; a rebuild's writer raises no stimulus."""
        return SqlMobilityStore(
            self._engine, metrics=self._metrics, build_id=build_id,
            registration=self._aggregates.registration,
            presence_gap_ms=self._presence_gap_ms, raise_stimuli=raise_stimuli,
        )

    def unbound(self) -> SqlMobilityStore:
        """Resolve the current build on each read."""
        return SqlMobilityStore(
            self._engine, metrics=self._metrics, registration=self._aggregates.registration,
            presence_gap_ms=self._presence_gap_ms,
        )

    def for_audience(self, unit: str) -> SqlMobilityStore:
        return SqlMobilityStore(
            self._engine, metrics=self._metrics, build_id=self._build_id, audience_unit=unit,
            registration=self._aggregates.registration or self._engine.get_execution_options().get(
                "item_registration",
            ),
        )

    @property
    def build_id(self) -> int | None:
        return self._build_id

    def _build_scope(
        self, build: _ReadFrom, table: sa.Table, *, unavailable: bool = False,
    ) -> Any:
        build_id, legacy, subject, units = build
        row = table.c
        unit = self._audience_unit
        visible = graph_visible(table, unit=unit)
        if unavailable:
            visible = sa.or_(~visible, aggregate_unavailable(table, unit=unit))
        scoped = sa.and_(row.build_id == build_id, row.state == "live", visible)
        if unit is not None and not legacy:
            return scoped & (row.unit == unit)

        copies = []
        for held in _COPIED if unit is None else (table,):
            scope = held.alias("scope_copy")
            last = scope.c.started_ts if "started_ts" in scope.c else scope.c.last_seen_ts
            # An unavailable unit copy still displaces the subject's unplaced build.
            owner = scope.c.unit == unit if unit is not None else sa.and_(
                scope.c.state == "live",
                scope.c.unit.is_not(None) if units is None else scope.c.unit.in_(units))
            # One just added has only what came since, and that must not replace another's.
            copies.append(
                sa.select(scope.c.unit)
                .where(
                    scope.c.build_id == build_id,
                    scope.c.subject_id == (row.subject_id if unit is not None else subject),
                    owner,
                )
                .group_by(scope.c.unit)
                .order_by(sa.func.max(last).desc(), sa.func.count().desc(), scope.c.unit)
                .limit(1)
                .correlate(table)
                .scalar_subquery()
            )
        return scoped & row.unit.is_not_distinct_from(sa.func.coalesce(*copies))

    def _in_build(self, build: _ReadFrom, table: sa.Table) -> Any:
        return sa.and_(self._build_scope(build, table),
                       ~aggregate_unavailable(table, unit=self._audience_unit))

    async def _read_scope(self, subject: str) -> _ReadFrom:
        build = await self._read_build()
        if self._audience_unit is not None:
            return _ReadFrom(build, await self._legacy_allowed(subject))
        registration, units = self._aggregates.registration, None
        if registration is not None:
            units = await registration.scope.known_person_units(subject)
            if units is None:
                raise RuntimeError("who is in which unit cannot be read")
        return _ReadFrom(build, False, subject, units)

    async def _legacy_allowed(self, subject: str) -> bool:
        registration = self._aggregates.registration
        return bool(self._audience_unit is not None and registration is not None and
                    set(await registration.scope.person_units(subject)) == {self._audience_unit})

    async def unavailable_windows(
        self, subject: str, arm: str, start: int, end: int,
    ) -> tuple[tuple[int, int], ...]:
        build = await self._read_scope(subject)
        query = held_mobility_overlap(
            lambda table: self._build_scope(build, table, unavailable=True),
            subject, arm, start, end,
        )
        async with self._engine.connect() as conn:
            result = await conn.execute(query)
            return ((start, end),) if result.scalar_one() else ()

    async def _read_build(self) -> int:
        """Raise when no build exists because an empty result would imply a completed fold."""
        if self._build_id is not None:
            return self._build_id
        async with self._reads.connect() as conn:
            build = (await conn.execute(sa.select(current_build_id()))).scalar_one_or_none()
        if build is None:
            raise NoRollupBuildError("no Rollup build is current yet")
        return int(build)

    async def places_with_aggregates(self, *, subject_id: str) -> list[dict[str, Any]]:
        """Aggregate by assigned place id because repeating containment checks can count one
        stay twice near overlapping places.
        """
        # Limit by recent sightings first because ordering by id would discard newly discovered
        # places.
        build = await self._read_scope(subject_id)
        places_stmt = (
            sa.select(PRESENCE_DERIVED_PLACES)
            .where(
                PRESENCE_DERIVED_PLACES.c.subject_id == subject_id,
                self._in_build(build, PRESENCE_DERIVED_PLACES),
            )
            .order_by(
                PRESENCE_DERIVED_PLACES.c.last_seen_ts.desc(),
                PRESENCE_DERIVED_PLACES.c.id.asc(),
            )
            .limit(_MAX_ANALYTICS_PLACES)
        )
        agg_stmt = (
            sa.select(
                PRESENCE_STAYS.c.place_id,
                sa.func.count().label("stay_count"),
                sa.func.coalesce(
                    sa.func.sum(
                        sa.func.greatest(
                            PRESENCE_STAYS.c.ended_ts - PRESENCE_STAYS.c.started_ts, 0,
                        )
                    ),
                    0,
                ).label("total_dwell_ms"),
            )
            .where(
                PRESENCE_STAYS.c.subject_id == subject_id,
                self._in_build(build, PRESENCE_STAYS),
                PRESENCE_STAYS.c.place_id.is_not(None),
            )
            .group_by(PRESENCE_STAYS.c.place_id)
        )
        async with self._reads.connect() as conn:
            places = (await conn.execute(places_stmt)).all()
            aggs = {r.place_id: r for r in (await conn.execute(agg_stmt)).all()}

        out: list[dict[str, Any]] = []
        for place in sorted(places, key=lambda p: p.id):
            agg = aggs.get(place.id)
            out.append(
                {
                    "id": place.id,
                    "kind": place.source_kind,
                    "label": place.label,
                    "saved": place.saved_place_id is not None,
                    "lat": place.lat,
                    "lng": place.lng,
                    "radius_m": place.radius_m,
                    "confidence": place.place_confidence,
                    "first_seen_ts": place.first_seen_ts,
                    "last_seen_ts": place.last_seen_ts,
                    "stay_count": int(agg.stay_count) if agg is not None else 0,
                    "total_dwell_ms": int(agg.total_dwell_ms) if agg is not None else 0,
                }
            )
        return out

    async def rhythm_bins(self, *, subject_id: str, window_ms: int) -> list[dict[str, int]]:
        """Split dwell across local hour boundaries because assigning an overnight stay to its
        starting hour distorts the forecast.
        """
        window_ms = min(max(window_ms, 0), 180 * 86400000)
        if window_ms == 0:
            return []
        now_ms = int(time.time() * 1000)
        cutoff_ms = now_ms - window_ms
        build = await self._read_scope(subject_id)
        stmt = (
            sa.select(PRESENCE_STAYS.c.started_ts, PRESENCE_STAYS.c.ended_ts)
            .where(
                PRESENCE_STAYS.c.subject_id == subject_id,
                self._in_build(build, PRESENCE_STAYS),
                PRESENCE_STAYS.c.ended_ts >= cutoff_ms,
            )
            .order_by(PRESENCE_STAYS.c.started_ts.desc())
            .limit(_MAX_ANALYTICS_POINTS)
        )
        async with self._reads.connect() as conn:
            rows = (await conn.execute(stmt)).all()

        bins: dict[int, dict[str, int]] = {}
        for row in rows:
            split = hour_of_week_bins(
                max(row.started_ts, cutoff_ms), min(row.ended_ts, now_ms),
                _ANALYTICS_TZ_NAME,
            )
            for how, dwell in split.items():
                bucket = bins.setdefault(how, {"stay_count": 0, "total_dwell_ms": 0})
                bucket["stay_count"] += 1
                bucket["total_dwell_ms"] += dwell
        return [
            {
                "hour_of_week": how,
                "stay_count": bins[how]["stay_count"],
                "total_dwell_ms": bins[how]["total_dwell_ms"],
            }
            for how in sorted(bins)
        ]

    async def stays_for_subject_window(
        self, *, subject_id: str, window_ms: int,
    ) -> list[dict[str, Any]]:
        """Read bounded stays with the kind and label of their assigned place in the same build."""
        window_ms = min(max(window_ms, 0), _MAX_ANALYTICS_WINDOW_MS)
        if window_ms == 0:
            return []
        cutoff_ms = int(time.time() * 1000) - window_ms
        build = await self._read_scope(subject_id)
        place_visible = graph_visible(PRESENCE_DERIVED_PLACES)
        if self._audience_unit is not None:
            place_visible = self._in_build(build, PRESENCE_DERIVED_PLACES) & (
                PRESENCE_DERIVED_PLACES.c.unit.is_not_distinct_from(PRESENCE_STAYS.c.unit)
            )
        stmt = (
            sa.select(
                PRESENCE_STAYS.c.started_ts, PRESENCE_STAYS.c.ended_ts,
                # For the model's maps lookups; a coordinate never enters a reply.
                PRESENCE_STAYS.c.lat, PRESENCE_STAYS.c.lng,
                PRESENCE_DERIVED_PLACES.c.source_kind.label("place_kind"),
                PRESENCE_DERIVED_PLACES.c.label.label("place_label"),
                PRESENCE_DERIVED_PLACES.c.saved_place_id.label("place_saved_id"),
            )
            .select_from(
                PRESENCE_STAYS.outerjoin(
                    PRESENCE_DERIVED_PLACES,
                    (PRESENCE_STAYS.c.place_id == PRESENCE_DERIVED_PLACES.c.id)
                    & place_visible,
                )
            )
            .where(
                PRESENCE_STAYS.c.subject_id == subject_id,
                self._in_build(build, PRESENCE_STAYS),
                PRESENCE_STAYS.c.started_ts >= cutoff_ms,
            )
            .order_by(PRESENCE_STAYS.c.started_ts.desc())
            .limit(_MAX_ANALYTICS_POINTS)
        )
        async with self._reads.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [
            {
                "started_ts": row.started_ts,
                "ended_ts": row.ended_ts,
                "lat": row.lat,
                "lng": row.lng,
                "place_kind": row.place_kind,
                "place_label": row.place_label,
                # Whether the label is a household name (Life360 saved) or
                # only the geocoded street of the spot.
                "place_saved": row.place_saved_id is not None,
            }
            for row in rows
        ]

    async def trips_with_corridors(
        self, *, subject_id: str, window_ms: int,
    ) -> dict[str, list[dict[str, Any]]]:
        """Read bounded trips with optional corridor metadata in one SELECT."""
        window_ms = min(max(window_ms, 0), _MAX_ANALYTICS_WINDOW_MS)
        if window_ms == 0:
            return {"trips": [], "corridors": []}
        cutoff_ms = int(time.time() * 1000) - window_ms
        build = await self._read_scope(subject_id)
        corridor_visible = graph_visible(PRESENCE_CORRIDORS)
        if self._audience_unit is not None:
            corridor_visible = self._in_build(build, PRESENCE_CORRIDORS) & (
                PRESENCE_CORRIDORS.c.unit.is_not_distinct_from(PRESENCE_TRIPS.c.unit)
            )
        stmt = (
            sa.select(
                PRESENCE_TRIPS.c.id.label("trip_id"),
                PRESENCE_TRIPS.c.started_ts,
                PRESENCE_TRIPS.c.ended_ts,
                PRESENCE_TRIPS.c.distance_m,
                PRESENCE_TRIPS.c.avg_speed_kmh,
                PRESENCE_TRIPS.c.fix_count,
                PRESENCE_CORRIDORS.c.id.label("corridor_id"),
                PRESENCE_CORRIDORS.c.sequence.label("corridor_sequence"),
                PRESENCE_CORRIDORS.c.sample_count.label("corridor_sample_count"),
                PRESENCE_CORRIDORS.c.first_seen_ts.label("corridor_first_seen_ts"),
                PRESENCE_CORRIDORS.c.last_seen_ts.label("corridor_last_seen_ts"),
            )
            .select_from(
                PRESENCE_TRIPS.outerjoin(
                    PRESENCE_CORRIDORS,
                    (PRESENCE_TRIPS.c.corridor_id == PRESENCE_CORRIDORS.c.id)
                    & corridor_visible,
                )
            )
            .where(
                PRESENCE_TRIPS.c.subject_id == subject_id,
                self._in_build(build, PRESENCE_TRIPS),
                PRESENCE_TRIPS.c.started_ts >= cutoff_ms,
            )
            .order_by(PRESENCE_TRIPS.c.started_ts.desc())
            .limit(_MAX_ANALYTICS_POINTS)
        )
        async with self._reads.connect() as conn:
            rows = (await conn.execute(stmt)).all()

        trips: list[dict[str, Any]] = []
        corridors: dict[int, dict[str, Any]] = {}
        for row in rows:
            trips.append(
                {
                    "id": row.trip_id,
                    "started_ts": row.started_ts,
                    "ended_ts": row.ended_ts,
                    "distance_m": row.distance_m,
                    "avg_speed_kmh": row.avg_speed_kmh,
                    "fix_count": row.fix_count,
                    "corridor_id": row.corridor_id,
                    "corridor_sample_count": row.corridor_sample_count,
                }
            )
            if row.corridor_id is not None and row.corridor_id not in corridors:
                corridors[row.corridor_id] = {
                    "id": row.corridor_id,
                    "sample_count": row.corridor_sample_count,
                    "first_seen_ts": row.corridor_first_seen_ts,
                    "last_seen_ts": row.corridor_last_seen_ts,
                    "sequence": list(row.corridor_sequence or ()),
                }
        return {
            "trips": trips,
            "corridors": sorted(corridors.values(), key=lambda corridor: corridor["id"]),
        }

    async def stays_for_subject(self, *, subject_id: str) -> list[Stay]:
        build = await self._read_scope(subject_id)
        stmt = (
            sa.select(PRESENCE_STAYS)
            .where(
                PRESENCE_STAYS.c.subject_id == subject_id,
                self._in_build(build, PRESENCE_STAYS),
            )
            .order_by(PRESENCE_STAYS.c.started_ts.asc(), PRESENCE_STAYS.c.id.asc())
        )
        async with self._reads.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [
            Stay(
                subject_id=r.subject_id, person_id=r.person_id, circle_id=r.circle_id,
                started_ts=r.started_ts, ended_ts=r.ended_ts,
                lat=r.lat, lng=r.lng, radius_m=r.radius_m, fix_count=r.fix_count,
                address=r.address, place_id=r.place_id,
            )
            for r in rows
        ]

    async def trips_for_subject(self, *, subject_id: str) -> list[Trip]:
        """Every trip for the subject in the build, oldest first, WITH its
        road-name sequence."""
        build = await self._read_scope(subject_id)
        stmt = (
            sa.select(PRESENCE_TRIPS)
            .where(
                PRESENCE_TRIPS.c.subject_id == subject_id,
                self._in_build(build, PRESENCE_TRIPS),
            )
            .order_by(PRESENCE_TRIPS.c.started_ts.asc(), PRESENCE_TRIPS.c.id.asc())
        )
        async with self._reads.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_trip_from_row(r) for r in rows]

    async def places_for_subject(
        self, *, subject_id: str, also: Collection[str] = (),
    ) -> list[DerivedPlace]:
        """Return all places by id because one subject can have multiple homes; `also` those of
        others whom this audience reads alike."""
        build = await self._read_scope(subject_id)
        stmt = (
            sa.select(PRESENCE_DERIVED_PLACES)
            .where(
                PRESENCE_DERIVED_PLACES.c.subject_id.in_((subject_id, *also)),
                self._in_build(build, PRESENCE_DERIVED_PLACES),
            )
            .order_by(PRESENCE_DERIVED_PLACES.c.id.asc())
        )
        async with self._reads.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [_place_from_row(r) for r in rows]

    async def places_for_subjects(self, subjects: Collection[str]) -> list[DerivedPlace]:
        """`places_for_subject` of many, in one statement for all that are read alike."""
        alike: dict[bool | str, list[str]] = {}
        for subject in sorted(set(subjects)):
            alone = self._audience_unit is None  # each is read from a copy of their own
            alike.setdefault(
                subject if alone else await self._legacy_allowed(subject), []).append(subject)
        return [place for first, *also in alike.values()
                for place in await self.places_for_subject(subject_id=first, also=also)]

    async def place_by_id(self, *, place_id: int) -> DerivedPlace | None:
        """Resolve the exact place named this turn, including across a build switch."""
        table = PRESENCE_DERIVED_PLACES
        stmt = sa.select(table).where(
            table.c.id == place_id, ~aggregate_unavailable(table, unit=self._audience_unit),
        )
        unit = self._audience_unit
        visibility = (graph_visible(table) if unit is None
                      else self._build_scope(_ReadFrom(table.c.build_id, True), table))
        async with self._reads.connect() as conn:
            row = (await conn.execute(stmt.where(visibility))).first()
        if row is None or (unit is not None and row.unit is None
                           and not await self._legacy_allowed(row.subject_id)):
            return None
        return _place_from_row(row)

    async def tagged_places(self) -> list[TaggedPlace]:
        """Every live Life360 saved place across every circle; each one is its
        own place, never merged with another."""
        places = PRESENCE_PLACES.c
        registration = self._aggregates.registration
        # What a unit that is off still has may be gone from the circle since.
        named = sa.true() if registration is None else sa.or_(
            places.unit.is_(None), places.unit.in_(registration.scope.units_on()))
        stmt = (
            sa.select(PRESENCE_PLACES).ext(distinct_on(places.circle_id, places.place_id))
            .where(places.state == "live", graph_visible(PRESENCE_PLACES), named)
            .order_by(places.circle_id, places.place_id, places.updated_ms.desc())
        )
        async with self._reads.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [
            TaggedPlace(
                circle_id=r.circle_id, place_id=r.place_id, name=r.name,
                lat=r.lat, lng=r.lng, radius_m=r.radius_m,
            )
            for r in rows
        ]

    async def corridors_for_subject(self, *, subject_id: str) -> list[StoredCorridor]:
        build = await self._read_scope(subject_id)
        stmt = (
            sa.select(PRESENCE_CORRIDORS)
            .where(
                PRESENCE_CORRIDORS.c.subject_id == subject_id,
                self._in_build(build, PRESENCE_CORRIDORS),
            )
            .order_by(PRESENCE_CORRIDORS.c.id.asc())
        )
        async with self._reads.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [
            StoredCorridor(
                id=r.id, subject_id=r.subject_id, sequence=tuple(r.sequence),
                sample_count=r.sample_count, first_seen_ts=r.first_seen_ts,
                last_seen_ts=r.last_seen_ts,
            )
            for r in rows
        ]

    # -- the fold -----------------------------------------------------------

    async def fold_state(self, *, subject_id: str) -> FoldState | None:
        stmt = sa.select(ROLLUP_FOLD_STATE).where(
            ROLLUP_FOLD_STATE.c.build_id == self._bound(),
            ROLLUP_FOLD_STATE.c.subject_id == subject_id,
        )
        async with self._reads.connect() as conn:
            r = (await conn.execute(stmt)).first()
        return None if r is None else _state_from_row(r)

    async def fixes_since(
        self, *, person_ids: Sequence[str], after: EventPosition, through_ms: int, limit: int,
    ) -> list[FixEvent]:
        """The admitted fixes recorded after `after`, in order; units' copies of one count once."""
        fix = PRESENCE_FIXES.c
        first_fix = PRESENCE_FIXES.alias("original_fix").c
        copied_fix = sa.exists().where(
            first_fix.circle_id == fix.circle_id, first_fix.person_id == fix.person_id,
            first_fix.ts == fix.ts, first_fix.id < fix.id,
        )
        stmt = (
            sa.select(
                fix.id, fix.ts, fix.lat, fix.lng, fix.address, fix.is_driving, fix.recorded_at,
            )
            .where(
                admitted_fix(),
                fix.recorded_at <= through_ms, ~copied_fix, graph_visible(PRESENCE_FIXES),
                sa.tuple_(fix.recorded_at, fix.id) > sa.tuple_(after.recorded_ms, after.id),
            )
            .order_by(fix.recorded_at, fix.id)
            .limit(limit)
        )
        # A page for each id: the index is in order within one person, so one read of several ids
        # would sort all that remains of their history.
        rows: list[Any] = []
        async with self._reads.connect() as conn:
            for person in set(person_ids):
                rows += (await conn.execute(stmt.where(fix.person_id == person))).all()
        rows = sorted(rows, key=lambda r: (r.recorded_at, r.id))[:limit]
        return [
            FixEvent(
                position=EventPosition(int(r.recorded_at), int(r.id)),
                fix=RawFix(
                    id=r.id, ts=r.ts, lat=r.lat, lng=r.lng, address=r.address,
                    is_driving=bool(r.is_driving) if r.is_driving is not None else None,
                ),
            )
            for r in rows
        ]

    async def latest_poll_ms(
        self, *, circle_ids: Sequence[str], through_ms: int,
    ) -> int | None:
        """When one of these circles was last read with success, as recorded by `through_ms`."""
        poll = SOURCE_HEALTH.c
        newest: list[int] = []
        async with self._reads.connect() as conn:
            for circle in circle_ids:
                at = await conn.scalar(
                    sa.select(poll.at_ms).where(
                        poll.source == "presence", poll.scope == circle, poll.event == "poll",
                        poll.outcome == "ok", _ms(poll.recorded_at) <= through_ms,
                        collector_readings(),
                    ).order_by(poll.at_ms.desc(), poll.id.desc()).limit(1),
                )
                if at is not None:
                    newest.append(int(at))
        return max(newest, default=None)

    async def fixes_by_id(self, *, ids: Sequence[int]) -> list[RawFix]:
        """The fixes a fold holds undecided, in the order it holds them. A
        fix no longer in the table (retention removed it) is simply absent."""
        if not ids:
            return []
        stmt = sa.select(
            PRESENCE_FIXES.c.id, PRESENCE_FIXES.c.ts, PRESENCE_FIXES.c.lat,
            PRESENCE_FIXES.c.lng, PRESENCE_FIXES.c.address, PRESENCE_FIXES.c.is_driving,
        ).where(PRESENCE_FIXES.c.id.in_(list(ids)), graph_visible(PRESENCE_FIXES))
        async with self._reads.connect() as conn:
            rows = {r.id: r for r in (await conn.execute(stmt)).all()}
        return [
            RawFix(
                id=r.id, ts=r.ts, lat=r.lat, lng=r.lng, address=r.address,
                is_driving=bool(r.is_driving) if r.is_driving is not None else None,
            )
            for i in ids if (r := rows.get(i)) is not None
        ]

    async def _seed_fix_for_test(self, **kw: Any) -> None:
        """Seed comparable fix records for store contracts. The live collector owns writes."""
        async with self._engine.begin() as conn:
            await conn.execute(sa.insert(PRESENCE_FIXES), {"circle_id": "c1", **kw})

    async def _seed_poll_for_test(
        self, *, at_ms: int, recorded_ms: int | None = None, scope: str = "c1",
        outcome: str = "ok",
    ) -> None:
        """Seed poll history with recording time defaulting to cycle completion."""
        recorded = at_ms if recorded_ms is None else recorded_ms
        async with self._engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH), {
                "source": "presence", "scope": scope, "event": "poll",
                "outcome": outcome, "at_ms": at_ms,
                "recorded_at": datetime.fromtimestamp(recorded // 1000, tz=UTC)
                + timedelta(milliseconds=recorded % 1000),
            })

    async def _seed_build_for_test(self, *, current: bool = False) -> int:
        """Seed builds while preserving the single-current-build invariant."""
        async with self._engine.begin() as conn:
            if current:
                await conn.execute(
                    sa.update(ROLLUP_BUILD).where(ROLLUP_BUILD.c.status == "current")
                    .values(status="superseded")
                )
            result = await conn.execute(
                sa.insert(ROLLUP_BUILD).values(
                    code_version="test", params_sha256="",
                    status="current" if current else "building",
                ).returning(ROLLUP_BUILD.c.id)
            )
            return int(result.scalar_one())

    async def _seed_trips_for_test(self, trips: list[Trip]) -> None:
        """Seed trips inside the bound build."""
        await self.commit_fold(
            subject_id=trips[0].subject_id if trips else "", stays=[], trips=trips,
            state=FoldState(),
        )

    async def _seed_tagged_place_for_test(self, tag: TaggedPlace) -> None:
        """Seed saved places without taking over the collector's live writes."""
        async with self._engine.begin() as conn:
            await conn.execute(sa.insert(PRESENCE_PLACES), {
                "circle_id": tag.circle_id, "place_id": tag.place_id,
                "name": tag.name, "lat": tag.lat, "lng": tag.lng,
                "radius_m": tag.radius_m, "updated_ms": 0,
            })

    async def aclose(self) -> None:
        await self._engine.dispose()
