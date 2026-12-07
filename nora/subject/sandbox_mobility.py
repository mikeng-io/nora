"""Rebuild mobility outputs from the held inputs of one disposable rewind."""

from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.analytics.rollup import MobilityRollup, RollupConfig
from nora.config import AnalyticsConfig
from nora.domain.mobility import DerivedPlace, Stay, TaggedPlace, Trip
from nora.domain.rollup import StoredCorridor, lineage_json, presence_lineage
from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.geocode_cache import SqlGeocodeCacheStore
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.mobility import SqlMobilityStore, _place_from_row, _trip_from_row
from nora.infra.sql.schema import (
    PRESENCE_CORRIDORS,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_OCCUPANCY,
    PRESENCE_PLACE_RHYTHM,
    PRESENCE_PLACES,
    PRESENCE_STAYS,
    PRESENCE_TRIPS,
    ROLLUP_BUILD,
    ROW_HISTORY,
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


async def affected_scopes(
    conn: AsyncConnection, clocks: dict[tuple[str, str], ClockChecks], params: dict[str, object],
    *, indexed: bool, at: datetime, template_cut: datetime,
) -> dict[MobilityScope, set[str]]:
    """Find lanes touched by source changes or stale outputs, before any rows are removed."""
    affected: dict[MobilityScope, set[str]] = {}
    for table in (*_PLACES, PRESENCE_CORRIDORS, PRESENCE_STAYS, PRESENCE_TRIPS):
        observed = clocks["public", table.name].observed_sql(
            indexed=indexed, bounded="through_at" in params,
        )
        lane = "corridors" if table in {PRESENCE_TRIPS, PRESENCE_CORRIDORS} else "places"
        candidates = sa.select(table.c.build_id, table.c.unit, table.c.subject_id).where(
            sa.text(observed),
        )
        if table in {PRESENCE_STAYS, PRESENCE_TRIPS}:
            changed = sa.text(f"""
                SELECT t.build_id, t.unit, t.subject_id
                FROM trial_delta d JOIN {table.name} t ON t.id = (d.row_key->>'id')::integer
                WHERE d.table_name = :family
                UNION
                SELECT holder.build_id, holder.unit, holder.subject_id
                FROM trial_delta d, jsonb_populate_record(NULL::{table.name}, d.image) holder
                WHERE d.table_name = :family AND d.image IS NOT NULL
            """)  # noqa: S608 -- static table objects
            for build, unit, subject in await conn.execute(changed, {"family": table.name}):
                affected.setdefault(MobilityScope(build, unit, subject), set()).add(lane)
        else:
            history = ROW_HISTORY.c
            historical = sa.select(
                history.image["build_id"].as_integer(), history.image["unit"].as_string(),
                history.image["subject_id"].as_string(),
            ).where(
                history.table_name == table.name,
                history.recorded_at > at, history.recorded_at <= template_cut,
            ).distinct()
            for build, unit, subject in await conn.execute(historical):
                if build is not None and subject is not None:
                    affected.setdefault(MobilityScope(build, unit, subject), set()).add(lane)
        for build, unit, subject in await conn.execute(candidates.distinct(), params):
            affected.setdefault(MobilityScope(build, unit, subject), set()).add(lane)

    tags = PRESENCE_PLACES.c
    observed_tags = clocks["public", PRESENCE_PLACES.name].observed_sql(
        indexed=indexed, bounded="through_at" in params,
    )
    changed_tags = sa.select(tags.unit).where(sa.text(observed_tags)).union(sa.text("""
        SELECT row_key->>'unit' FROM trial_delta WHERE table_name = 'presence_places'
    """).columns(sa.column("unit"))).subquery()
    stays = PRESENCE_STAYS.c
    for build, unit, subject in await conn.execute(sa.select(
        stays.build_id, stays.unit, stays.subject_id,
    ).where(sa.exists(
        sa.select(1).select_from(changed_tags).where(
            changed_tags.c.unit.is_not_distinct_from(stays.unit),
        ),
    )).distinct(), params):
        affected.setdefault(MobilityScope(build, unit, subject), set()).add("places")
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
    analytics: AnalyticsConfig, deleted: dict[str, int],
    clocks: dict[tuple[str, str], ClockChecks], params: dict[str, object],
) -> None:
    config = RollupConfig(**{field.name: getattr(analytics, field.name) for field in fields(
        RollupConfig,
    )})
    geocode = SqlGeocodeCacheStore(conn.engine, connection=conn)
    for scope, dirty in scopes.items():
        store = _HeldStore(conn, scope, at, deleted)
        if not await conn.scalar(sa.select(sa.exists().where(ROLLUP_BUILD.c.id == scope.build_id))):
            for family in (*_PLACES, PRESENCE_CORRIDORS):
                await store._delete(family)
            continue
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
