"""Rebuild mobility outputs from the held inputs of one disposable rewind."""

from dataclasses import dataclass, field, fields
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.analytics.rollup import MobilityRollup, RollupConfig
from nora.config import AnalyticsConfig
from nora.domain.mobility import TAG_MERGE_RADIUS_M, DerivedPlace, Stay, TaggedPlace, Trip
from nora.domain.rollup import StoredCorridor, lineage_json, presence_lineage
from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.geocode_cache import SqlGeocodeCacheStore
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.history import HISTORY_TABLES
from nora.infra.sql.mobility import SqlMobilityStore, _place_from_row, _trip_from_row
from nora.infra.sql.schema import (
    GEOCODE_CACHE,
    PRESENCE_CORRIDORS,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_FIXES,
    PRESENCE_OCCUPANCY,
    PRESENCE_PLACE_RHYTHM,
    PRESENCE_PLACES,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    ROLLUP_BUILD,
)
from nora.subject.eval_evidence import EvidenceError
from nora.subject.trial_time_gate import ClockChecks

_PLACES = (PRESENCE_OCCUPANCY, PRESENCE_PLACE_RHYTHM, PRESENCE_DERIVED_PLACES)
DERIVED_MOBILITY = frozenset(table.name for table in (*_PLACES, PRESENCE_CORRIDORS))
_GRAPH_DELTA = sa.table(
    "trial_graph_delta", sa.column("unit"), sa.column("id"), sa.column("source"),
)


@dataclass(frozen=True)
class MobilityScope:
    build_id: int
    unit: str | None
    subject: str


@dataclass
class MobilityRewind:
    subjects: int = 0
    deleted: dict[str, int] = field(default_factory=dict)


_INPUTS = (PRESENCE_STAYS, PRESENCE_TRIPS, PRESENCE_FIXES, PRESENCE_PLACES, GEOCODE_CACHE)


def _input_key_match(table: sa.Table) -> str:
    return " AND ".join(
        f't."{key}" IS NOT DISTINCT FROM k."{key}"' if key == "unit"
        else f't."{key}" = k."{key}"'
        for key in HISTORY_TABLES[table.name]
    )


async def capture_inputs(
    conn: AsyncConnection, clocks: dict[tuple[str, str], ClockChecks],
    window: dict[str, object], *, indexed: bool,
) -> None:
    """Journal only input keys with a source clock or staged history in this interval."""
    await conn.execute(sa.text("""
        CREATE TEMP TABLE trial_mobility_before (
            family text, row_key jsonb, image jsonb, PRIMARY KEY (family, row_key)
        ) ON COMMIT DROP
    """))
    for table in _INPUTS:
        keys = ", ".join(f"""'{key}', "{key}" """ for key in HISTORY_TABLES[table.name])
        observed = clocks["public", table.name].observed_sql(indexed=indexed, bounded=True)
        await conn.execute(sa.text(f"""
            WITH candidates AS (
                SELECT d.row_key FROM trial_delta d
                WHERE d.table_name = :family AND EXISTS (
                    SELECT FROM row_history h
                    WHERE h.table_name = d.table_name AND h.row_key = d.row_key
                      AND h.recorded_at > :at AND h.recorded_at <= :through_at
                )
                UNION
                SELECT jsonb_build_object({keys}) FROM {table.name} WHERE {observed}
            )
            INSERT INTO trial_mobility_before
            SELECT :family, c.row_key, to_jsonb(t)
            FROM candidates c
            CROSS JOIN LATERAL jsonb_populate_record(NULL::{table.name}, c.row_key) k
            LEFT JOIN {table.name} t ON {_input_key_match(table)}
        """), window | {"family": table.name})  # noqa: S608 -- fixed input tables and catalog clocks
    await conn.execute(sa.text("ANALYZE trial_mobility_before"))


def _changed_inputs(table: sa.Table) -> str:
    return f"""
        WITH RECURSIVE changed AS (
            SELECT b.image AS prior, to_jsonb(t) AS held
            FROM trial_mobility_before b
            CROSS JOIN LATERAL jsonb_populate_record(NULL::{table.name}, b.row_key) k
            LEFT JOIN {table.name} t ON {_input_key_match(table)}
            WHERE b.family = :family AND b.image IS DISTINCT FROM to_jsonb(t)
        ), images AS (
            SELECT prior AS image FROM changed WHERE prior IS NOT NULL
            UNION ALL SELECT held AS image FROM changed WHERE held IS NOT NULL
        ), inputs AS (
            SELECT x.* FROM images, jsonb_populate_record(NULL::{table.name}, images.image) x
        )
    """  # noqa: S608 -- fixed input tables


def _nearby(lat: str, lng: str, radius: str) -> str:
    # Use a conservative box for candidate selection. The production derivation
    # uses precise distances to choose a tag or label.
    return (f"abs(p.lat - {lat}) <= ({radius}) / 110000.0 AND "
            f"abs(p.lng - {lng}) * cos(radians(p.lat)) <= ({radius}) / 110000.0")


async def affected_scopes(
    conn: AsyncConnection, analytics: AnalyticsConfig,
) -> dict[MobilityScope, set[str]]:
    """Resolve changed inputs to held subject/build/unit lanes after the source writes."""
    affected: dict[MobilityScope, set[str]] = {}
    # A moved or removed tag can split a connected group across circles.
    # Walk from both its prior and held location within the same observing unit.
    tag_group = f"""
        , tag_group AS (
            SELECT unit, place_id, lat, lng, radius_m FROM inputs WHERE state = 'live'
            UNION
            SELECT p.unit, p.place_id, p.lat, p.lng, p.radius_m
            FROM tag_group x JOIN presence_places p
              ON p.unit IS NOT DISTINCT FROM x.unit AND {_nearby("x.lat", "x.lng", ":merge_radius")}
             AND p.state = 'live'
        )
    """  # noqa: S608 -- fixed predicate
    tags_nearby = _nearby("x.lat", "x.lng", "greatest(x.radius_m, :match_radius)")
    geocode_nearby = _nearby("x.lat_rounded", "x.lng_rounded", ":label_radius")
    lookups = (
        (PRESENCE_STAYS, "places", "FROM inputs p"),
        (PRESENCE_TRIPS, "corridors", "FROM inputs p"),
        # Fixes feed the stored stays/trips upstream; their event times identify
        # the retained spans they can affect without dirtying a whole circle.
        *((PRESENCE_FIXES, lane, f"""
            FROM inputs x JOIN {span.name} p
              ON p.person_id = x.person_id AND p.circle_id = x.circle_id
             AND p.unit IS NOT DISTINCT FROM x.unit AND x.ts BETWEEN p.started_ts AND p.ended_ts
        """) for span, lane in ((PRESENCE_STAYS, "places"), (PRESENCE_TRIPS, "corridors"))),
        (PRESENCE_PLACES, "places", f"""
            FROM tag_group x JOIN presence_stays p
              ON p.unit IS NOT DISTINCT FROM x.unit AND {tags_nearby}
            UNION SELECT p.build_id, p.unit, p.subject_id
            FROM tag_group x JOIN presence_derived_places p
              ON p.unit IS NOT DISTINCT FROM x.unit
             AND (p.saved_place_id = x.place_id OR {tags_nearby})
        """),  # noqa: S608 -- fixed predicate
        (GEOCODE_CACHE, "places", f"""
            FROM inputs x JOIN presence_derived_places p ON {geocode_nearby}
        """),
    )
    for table, lane, lookup in lookups:
        inputs = _changed_inputs(table)
        if table is PRESENCE_PLACES:
            inputs += tag_group
        stmt = sa.text(inputs + "SELECT DISTINCT p.build_id, p.unit, p.subject_id " + lookup)
        params = {"family": table.name, "match_radius": analytics.place_match_radius_m,
                  "merge_radius": TAG_MERGE_RADIUS_M, "label_radius": analytics.cluster_eps_m}
        for build, unit, subject in await conn.execute(stmt, params):
            affected.setdefault(MobilityScope(build, unit, subject), set()).add(lane)
    return affected


class _HeldStore(SqlMobilityStore):
    """Run the ordinary derivation with transactional, single-unit persistence."""

    def __init__(
        self, conn: AsyncConnection, scope: MobilityScope, at: datetime, deleted: dict[str, int],
    ) -> None:
        super().__init__(conn.engine, build_id=scope.build_id)
        self._conn, self._scope, self._at, self._deleted = conn, scope, at, deleted

    def _lane(self, table: sa.Table) -> tuple[Any, ...]:
        return (table.c.build_id == self._scope.build_id,
                table.c.unit.is_not_distinct_from(self._scope.unit),
                table.c.subject_id == self._scope.subject)

    async def _held(self, table: sa.Table, order: Any) -> Any:
        return (await self._conn.execute(sa.select(table).where(
            *self._lane(table), table.c.state == "live",
            graph_visible(table), ~aggregate_unavailable(table),
        ).order_by(order))).all()

    async def stays_for_subject(self, *, subject_id: str) -> list[Stay]:
        rows = await self._held(PRESENCE_STAYS, PRESENCE_STAYS.c.started_ts)
        return [Stay(**{col.name: row._mapping[col.name] for col in fields(Stay)}) for row in rows]

    async def trips_for_subject(self, *, subject_id: str) -> list[Trip]:
        return [_trip_from_row(row) for row in await self._held(
            PRESENCE_TRIPS, PRESENCE_TRIPS.c.started_ts,
        )]

    async def places_for_subject(self, *, subject_id: str) -> list[DerivedPlace]:
        return [_place_from_row(row) for row in await self._held(
            PRESENCE_DERIVED_PLACES, PRESENCE_DERIVED_PLACES.c.id,
        )]

    async def corridors_for_subject(self, *, subject_id: str) -> list[StoredCorridor]:
        return [StoredCorridor(
            row.id, row.subject_id, tuple(row.sequence), row.sample_count,
            row.first_seen_ts, row.last_seen_ts,
        ) for row in await self._held(PRESENCE_CORRIDORS, PRESENCE_CORRIDORS.c.id)]

    async def tagged_places(self) -> list[TaggedPlace]:
        table = PRESENCE_PLACES
        row = table.c
        stmt = sa.select(table).ext(distinct_on(row.circle_id, row.place_id)).where(
            row.state == "live", row.unit.is_not_distinct_from(self._scope.unit),
            graph_visible(table),
        ).order_by(row.circle_id, row.place_id, row.updated_ms.desc())
        return [TaggedPlace(r.circle_id, r.place_id, r.name, r.lat, r.lng, r.radius_m)
                for r in await self._conn.execute(stmt)]

    async def _remember(self, table: sa.Table, rows: list[Any]) -> None:
        keys = [{"unit": self._scope.unit, "id": row.graph_id, "source": table.name}
                for row in rows if row.graph_id is not None]
        if keys:
            await self._conn.execute(pg_insert(_GRAPH_DELTA).on_conflict_do_nothing(), keys)

    async def _delete(self, table: sa.Table, *where: Any) -> None:
        rows = (await self._conn.execute(sa.delete(table).where(
            *self._lane(table), *where,
        ).returning(table.c.graph_id))).all()
        await self._remember(table, list(rows))
        if rows:
            self._deleted[table.name] = self._deleted.get(table.name, 0) + len(rows)

    async def _write(self, table: sa.Table, where: tuple[Any, ...], values: dict[str, Any]) -> int:
        old = (await self._conn.execute(sa.select(table).where(
            *self._lane(table), *where,
        ))).mappings().one_or_none()
        recorded_at = old["recorded_at"] if old else self._at
        payload = {
            **values, "subject_id": self._scope.subject, "build_id": self._scope.build_id,
            "build_lineage": lineage_json(presence_lineage(self._scope.subject)),
            "recorded_at": min(recorded_at, self._at),
        }
        if self._scope.unit is not None:
            payload.update(await self._aggregates.presence_planes(
                self._conn, table, payload, unit=self._scope.unit,
            ))
            if old is not None and old["graph_id"] != payload["graph_id"]:
                payload["replaces"] = None
        stmt: sa.Insert | sa.Update
        if old is None:
            stmt = sa.insert(table)
        else:
            await self._remember(table, [old])
            stmt = sa.update(table).where(*self._lane(table), *where)
        id_column = table.c.get("id")
        if id_column is None:
            await self._conn.execute(stmt.values(payload))
            return 0
        row_id = await self._conn.scalar(stmt.values(payload).returning(id_column))
        if not isinstance(row_id, int):
            raise EvidenceError("trial cut: rebuilt mobility identity was not written")
        return row_id

    async def save_place(self, *, subject_id: str, place_id: int | None, circle_id: str,
                         kind: str, confidence: float, **values: Any) -> int:
        table = PRESENCE_DERIVED_PLACES
        return await self._write(table, (table.c.id == place_id,), {
            **values, "circle_id": circle_id, "source_kind": kind, "place_confidence": confidence,
        })

    async def save_corridor(
        self, *, subject_id: str, corridor_id: int | None, **values: Any,
    ) -> int:
        table = PRESENCE_CORRIDORS
        values["sequence"] = list(values["sequence"])
        return await self._write(table, (table.c.id == corridor_id,), values)

    async def delete_places(self, *, subject_id: str, place_ids: list[int]) -> None:
        if not place_ids:
            return
        for table in (PRESENCE_OCCUPANCY, PRESENCE_PLACE_RHYTHM):
            await self._delete(table, table.c.place_id.in_(place_ids))
        await self._delete(PRESENCE_DERIVED_PLACES, PRESENCE_DERIVED_PLACES.c.id.in_(place_ids))

    async def delete_corridors(self, *, subject_id: str, corridor_ids: list[int]) -> None:
        if corridor_ids:
            await self._delete(PRESENCE_CORRIDORS, PRESENCE_CORRIDORS.c.id.in_(corridor_ids))

    async def prune_orphan_buckets(self) -> None:
        place = PRESENCE_DERIVED_PLACES
        for table in (PRESENCE_OCCUPANCY, PRESENCE_PLACE_RHYTHM):
            held_place = sa.select(place.c.id).where(
                *self._lane(place), place.c.id == table.c.place_id, place.c.state == "live",
                graph_visible(place), ~aggregate_unavailable(place),
            )
            await self._delete(table, ~held_place.exists())

    async def refresh_observation(
        self, table: sa.Table, names: tuple[str, ...], observed: str, params: dict[str, object],
    ) -> None:
        """Refresh clocks and graph planes when reconciliation kept an equal row."""
        rows = await self._conn.execute(sa.select(table).where(
            *self._lane(table), table.c.state == "live", sa.text(observed),
            graph_visible(table), ~aggregate_unavailable(table),
        ), params)
        for row in rows.mappings():
            await self._write(table, (table.c.id == row["id"],), {
                name: row[name] for name in names
            })

    async def _relink(self, table: sa.Table, column: str, links: dict[int, int | None]) -> None:
        for start, target in links.items():
            await self._conn.execute(sa.update(table).where(
                *self._lane(table), table.c.state == "live", table.c.started_ts == start,
            ).values({column: target}))

    async def relink_stays(self, *, subject_id: str, links: dict[int, int | None]) -> None:
        await self._relink(PRESENCE_STAYS, "place_id", links)

    async def relink_trips(self, *, subject_id: str, links: dict[int, int | None]) -> None:
        await self._relink(PRESENCE_TRIPS, "corridor_id", links)

    async def replace_occupancy(
        self, *, subject_id: str, place_id: int, bins: dict[int, int], now_ms: int,
    ) -> None:
        table = PRESENCE_OCCUPANCY
        await self._delete(table, table.c.place_id == place_id, table.c.hour_of_week.not_in(bins))
        if not bins:
            await self._delete(PRESENCE_PLACE_RHYTHM, PRESENCE_PLACE_RHYTHM.c.place_id == place_id)
        for hour, dwell in sorted(bins.items()):
            await self._write(table, (table.c.place_id == place_id, table.c.hour_of_week == hour), {
                "place_id": place_id, "hour_of_week": hour, "dwell_ms": dwell, "updated_ts": now_ms,
            })

    async def upsert_rhythm(self, *, subject_id: str, place_id: int, now_ms: int,
                            **values: Any) -> None:
        table = PRESENCE_PLACE_RHYTHM
        await self._write(table, (table.c.place_id == place_id,), {
            **values, "place_id": place_id, "updated_ts": now_ms,
        })


async def rebuild_derived(
    conn: AsyncConnection, scopes: dict[MobilityScope, set[str]], at: datetime, before_ms: int,
    analytics: AnalyticsConfig, report: MobilityRewind,
    clocks: dict[tuple[str, str], ClockChecks], params: dict[str, object],
) -> None:
    subjects: set[str] = set()
    config = RollupConfig(**{field.name: getattr(analytics, field.name) for field in fields(
        RollupConfig,
    )})
    geocode = SqlGeocodeCacheStore(conn.engine, connection=conn)
    for scope, dirty in scopes.items():
        store = _HeldStore(conn, scope, at, report.deleted)
        if not await conn.scalar(sa.select(sa.exists().where(ROLLUP_BUILD.c.id == scope.build_id))):
            for family in (*_PLACES, PRESENCE_CORRIDORS):
                await store._delete(family)
            continue
        subjects.add(scope.subject)
        rollup = MobilityRollup(store=store, config=config, geocode_cache=geocode)
        if "places" in dirty:
            stays = await store.stays_for_subject(subject_id=scope.subject)
            await rollup._reconcile_places(
                subject_id=scope.subject, circle_id=stays[0].circle_id if stays else "",
                all_stays=stays, new_stays=[], tags=await store.tagged_places(), now_ms=before_ms,
            )
            await store.prune_orphan_buckets()
            await store.refresh_observation(
                PRESENCE_DERIVED_PLACES,
                ("circle_id", "lat", "lng", "radius_m", "source_kind", "place_confidence", "label",
                 "saved_place_id", "first_seen_ts", "last_seen_ts"),
                clocks["public", PRESENCE_DERIVED_PLACES.name].observed_sql(), params,
            )
        if "corridors" in dirty:
            await rollup._derive_corridors(subject_id=scope.subject)
            await store.refresh_observation(
                PRESENCE_CORRIDORS, ("sequence", "sample_count", "first_seen_ts", "last_seen_ts"),
                clocks["public", PRESENCE_CORRIDORS.name].observed_sql(), params,
            )
    report.subjects = len(subjects)
