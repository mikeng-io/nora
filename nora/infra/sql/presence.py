"""Deduplicate fixes by member and source timestamp because stationary phones can return one
position over many successful polls.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.api import ContractName
from nora.domain.changes import Change
from nora.domain.graph_registration import aggregate_graph_id
from nora.domain.presence import (
    MemberPositionData,
    PositionTarget,
    PresenceFix,
    SavedPlace,
    WireState,
)
from nora.infra.sql.changes import publish
from nora.infra.sql.cognitive_graph_schema import EXPIRED_COVERAGE
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.fix_admission import admitted_fix
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.item_registration import SqlItemRegistration, epoch_ms
from nora.infra.sql.presence_event_schema import PRESENCE_MEMBER_STATE
from nora.infra.sql.schema import PRESENCE_FIXES, PRESENCE_PLACES

log = logging.getLogger("nora.presence.store")

DEFAULT_RETENTION_DAYS = 180
_MS_PER_DAY = 86_400_000
_TEXTS = ARRAY(sa.Text)
#: What a person sees of a saved place: a snapshot that moves none of it is no change.
_SHOWN = ("name", "lat", "lng", "radius_m")


def fixes_at_clock(conn: AsyncConnection) -> sa.ColumnElement[bool]:
    """A replay can use a position only once the collector recorded it."""
    now = sql_clock(conn, None)
    if now is None:
        return sa.true()
    ms = int(now.timestamp() * 1000)
    return sa.and_(PRESENCE_FIXES.c.ts <= ms, PRESENCE_FIXES.c.recorded_at <= ms)


class PresenceStore:
    """Accept an engine independently so the collector can own its database lifecycle."""

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        retention_days: int = DEFAULT_RETENTION_DAYS,
        metrics: Any = None,
        registration: SqlItemRegistration | None = None,
        aggregate_graph: Any = None,
    ) -> None:
        """Inject metrics because storage cannot import observability. None disables counting."""
        self._engine = engine
        self._retention_days = retention_days
        self._metrics = metrics
        self._registration = registration
        self._aggregate_graph = aggregate_graph

    async def recorded_circles(self, person_ids: Sequence[str]) -> dict[str, tuple[str, ...]]:
        """Observed Record circles, not current provider membership or collection authority."""
        stmt = sa.select(PRESENCE_FIXES.c.person_id, PRESENCE_FIXES.c.circle_id).where(
            PRESENCE_FIXES.c.person_id.in_(person_ids)).distinct().order_by(
                PRESENCE_FIXES.c.person_id, PRESENCE_FIXES.c.circle_id)
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt.where(fixes_at_clock(conn)))).all()
        out: dict[str, list[str]] = {}
        for person, circle in rows:
            out.setdefault(person, []).append(circle)
        return {person: tuple(circles) for person, circles in out.items()}

    async def record_fix(self, *, fix: PresenceFix) -> bool:
        """Compare and insert in one transaction so a newer fix cannot slip between them. False
        means no unit advanced, as when a stationary phone repeats a position.
        """
        latest = sa.select(sa.func.max(PRESENCE_FIXES.c.ts)).where(
            PRESENCE_FIXES.c.circle_id == fix.circle_id,
            PRESENCE_FIXES.c.person_id == fix.person_id,
        )
        insert = sa.insert(PRESENCE_FIXES).values(
            circle_id=fix.circle_id,
            person_id=fix.person_id,
            ts=fix.ts,
            lat=fix.lat,
            lng=fix.lng,
            accuracy_m=fix.accuracy_m,
            is_driving=None if fix.is_driving is None else int(fix.is_driving),
            battery=fix.battery,
            address=fix.address,
            speed_kmh=fix.speed_kmh,
            wire_state=fix.wire_state.value,
            recorded_at=fix.recorded_at,
        )
        registration = self._registration
        units = await registration.scope.person_units(fix.person_id) if registration else ()
        written = False
        async with self._engine.begin() as conn:
            for unit in units or (None,):
                last_ts = (await conn.execute(
                    latest.where(PRESENCE_FIXES.c.unit.is_not_distinct_from(unit)),
                )).scalar_one_or_none()
                if last_ts is not None and fix.ts <= last_ts:
                    continue
                await conn.execute(insert.values(unit=unit))
                written = True
        return written

    async def locatable_members(self, *, circle_id: str) -> frozenset[str]:
        """The circle's persons whose last recorded state is not `unavailable`."""
        m = PRESENCE_MEMBER_STATE.c
        latest = sa.select(m.person_id, m.state).where(m.circle_id == circle_id).ext(
            distinct_on(m.person_id),
        ).order_by(m.person_id, m.at_ms.desc(), m.id.desc()).subquery()
        async with self._engine.connect() as conn:
            rows = await conn.scalars(sa.select(latest.c.person_id).where(
                latest.c.state != "unavailable",
            ))
            return frozenset(rows)

    async def record_member_state(
        self, *, circle_id: str, person_id: str, state: str, at_ms: int,
    ) -> bool:
        """Record a member's sharing state when it differs from the last one recorded."""
        m = PRESENCE_MEMBER_STATE.c
        async with self._engine.begin() as conn:
            last = await conn.scalar(sa.select(m.state).where(
                m.circle_id == circle_id, m.person_id == person_id,
            ).order_by(m.at_ms.desc(), m.id.desc()).limit(1).with_for_update())
            if last == state:
                return False
            await conn.execute(sa.insert(PRESENCE_MEMBER_STATE).values(
                circle_id=circle_id, person_id=person_id, state=state, at_ms=at_ms,
            ))
        return True

    async def latest_fix(
        self, *, circle_id: str, person_id: str, as_of_ms: int | None = None,
    ) -> PresenceFix | None:
        """Return None for missing fixes so whereis reports unavailable instead of zero
        coordinates.
        """
        stmt = (
            _select_fix()
            .where(
                PRESENCE_FIXES.c.circle_id == circle_id,
                PRESENCE_FIXES.c.person_id == person_id,
            )
            .order_by(PRESENCE_FIXES.c.ts.desc(), PRESENCE_FIXES.c.id.desc())
            .limit(1)
        )
        if as_of_ms is not None:
            stmt = stmt.where(PRESENCE_FIXES.c.ts <= as_of_ms,
                              PRESENCE_FIXES.c.recorded_at <= as_of_ms)
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt.where(fixes_at_clock(conn)))).first()
        return _row_to_fix(row) if row is not None else None

    async def read_positions(
        self, targets: Sequence[PositionTarget],
    ) -> dict[str, MemberPositionData]:
        """Batched map read: newest member state and newest admitted visible fix per
        `(person, circle)` in one connection and at most two statements, with no lock."""
        state_keys = [
            (target.person_id, circle_id, member_id)
            for target in targets
            for circle_id in sorted(target.circles)
            for member_id in target.identity_ids
        ]
        fix_keys = [
            (target.person_id, circle_id, member_id, unit)
            for target in targets
            for circle_id in sorted(target.circles)
            for member_id in target.identity_ids
            for unit in sorted(target.units)
            if unit
        ]
        states_by_person: dict[str, dict[str, WireState]] = {t.person_id: {} for t in targets}
        fixes_by_person: dict[str, dict[str, PresenceFix]] = {t.person_id: {} for t in targets}
        async with self._engine.connect() as conn:
            if not state_keys and not fix_keys:
                await conn.execute(sa.select(1))
            else:
                if state_keys:
                    await read_member_states(conn, state_keys, states_by_person)
                if fix_keys:
                    await _read_admitted_fixes(conn, fix_keys, fixes_by_person)
        return {
            t.person_id: MemberPositionData(
                states=states_by_person[t.person_id],
                fixes=fixes_by_person[t.person_id],
            )
            for t in targets
        }

    async def window(
        self, *, circle_id: str, person_id: str, since_ts: int, until_ts: int,
        as_of_ms: int | None = None,
    ) -> list[PresenceFix]:
        """Read the inclusive interval oldest first so movement history follows the order of
        fixes.
        """
        stmt = (
            _select_fix()
            .where(
                PRESENCE_FIXES.c.circle_id == circle_id,
                PRESENCE_FIXES.c.person_id == person_id,
                PRESENCE_FIXES.c.ts >= since_ts,
                PRESENCE_FIXES.c.ts <= until_ts,
            )
            .ext(distinct_on(PRESENCE_FIXES.c.ts))
            .order_by(PRESENCE_FIXES.c.ts.asc(), PRESENCE_FIXES.c.id.asc())
        )
        if as_of_ms is not None:
            stmt = stmt.where(PRESENCE_FIXES.c.recorded_at <= as_of_ms)
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt.where(fixes_at_clock(conn)))).all()
        return [_row_to_fix(r) for r in rows]

    async def replace_places(
        self, *, circle_id: str, places: list[SavedPlace], partial: bool = False,
        inputs: Sequence[Mapping[str, Any]] = (),
        observed_persons: Sequence[str] | None = None,
    ) -> None:
        """Apply the provider's snapshot of one circle's saved places in each observing unit;
        what a person saved is not in it and stays."""
        scope = self._registration.scope if self._registration else None
        placements = await scope.circle_placements(
            circle_id, observed_persons=observed_persons,
        ) if scope else {None: ()}
        by_id = {place.place_id: place for place in places}
        # Read before the write: the collector alone writes the provider's places.
        told = [unit for unit in placements or () if unit is not None and await self._moves(
            circle_id, unit, by_id, partial)]
        async with self._engine.begin() as conn:
            for unit, persons in (placements or {None: ()}).items():
                await self._write_place_heads(
                    conn, circle_id, unit, by_id, partial, inputs, persons,
                )
            if not partial and placements is not None:
                table = PRESENCE_PLACES
                prior_units = (
                    await conn.scalars(sa.select(table.c.unit).where(
                        table.c.circle_id == circle_id, table.c.state == "live",
                    ).distinct())
                ).all()
                for unit in prior_units:
                    if unit not in placements:
                        await self._write_place_heads(conn, circle_id, unit, {}, False, (), ())
                        told += [unit] if unit is not None else []
            for unit in told:
                await publish(conn, Change(ContractName.PRESENCE, ("places",), (circle_id, unit)))

    async def _moves(
        self, circle_id: str, unit: str, by_id: Mapping[str, SavedPlace], partial: bool,
    ) -> bool:
        """Whether a snapshot changes what a person sees of the provider's places."""
        held = {place.place_id: place for place in await self.places_for(
            circle_id=circle_id, unit=unit) if place.saved_by is None}
        return (not partial and bool(held.keys() - by_id.keys())) or any(
            key not in held or any(
                getattr(held[key], name) != getattr(place, name) for name in _SHOWN)
            for key, place in by_id.items())

    async def _write_place_heads(
        self, conn: AsyncConnection, circle_id: str, unit: str | None,
        by_id: dict[str, SavedPlace], partial: bool, inputs: Sequence[Mapping[str, Any]],
        persons: tuple[str, ...],
    ) -> None:
        table = PRESENCE_PLACES
        scope = (table.c.circle_id == circle_id, table.c.unit.is_not_distinct_from(unit))
        if not partial:
            gone = (await conn.execute(sa.select(table).where(
                *scope, table.c.state == "live", table.c.place_id.not_in(by_id),
            ).with_for_update())).mappings().all()
            for prior in gone:
                if prior["saved_by"] is not None:
                    continue  # A person's place is in no snapshot.
                if prior["graph_id"] is not None and self._aggregate_graph is not None:
                    payload = json.dumps(dict(prior), default=str, sort_keys=True)
                    await self._aggregate_graph.tombstone_in(
                        conn, table, row_id=prior["graph_id"], unit=unit,
                        content_hash=hashlib.sha256(payload.encode()).hexdigest(),
                    )
                else:
                    await conn.execute(sa.delete(table).where(
                        *scope, table.c.place_id == prior["place_id"],
                    ))
        for place in by_id.values():
            await self.write_place(conn, circle_id, unit, place, inputs, persons)

    async def alter_place(
        self, conn: AsyncConnection, unit: str, place: SavedPlace, *, name: str | None,
        updated_ms: int,
    ) -> bool:
        """Rename a person's place, or remove it when `name` is None, in the caller's
        transaction; False, changing nothing, when it no longer stands as `place` has it."""
        table = PRESENCE_PLACES
        held = await conn.execute(sa.update(table).where(
            table.c.circle_id == place.circle_id, table.c.place_id == place.place_id,
            table.c.unit == unit, table.c.state == "live",
            table.c.saved_by == place.saved_by, table.c.updated_ms == place.updated_ms,
        ).values(name=place.name if name is None else name, updated_ms=updated_ms,
                 asserted_at=epoch_ms(updated_ms)))
        if held.rowcount != 1:
            return False
        if name is None:
            if self._aggregate_graph is None:
                raise RuntimeError("a person's place is removed only with its registration")
            await self._aggregate_graph.tombstone_in(
                conn, table, unit=unit, row_id=aggregate_graph_id(
                    table.name, (place.circle_id, place.place_id, unit), None),
                content_hash=hashlib.sha256(repr(place).encode()).hexdigest())
        return True

    async def write_place(
        self, conn: AsyncConnection, circle_id: str, unit: str | None, place: SavedPlace,
        inputs: Sequence[Mapping[str, Any]], persons: tuple[str, ...],
    ) -> None:
        """Write one unit's copy of a place, registered, in the caller's transaction."""
        planes: dict[str, Any] = {}
        registration = self._registration
        if registration is not None and self._aggregate_graph is not None:
            at = epoch_ms(place.updated_ms)
            planes = await self._aggregate_graph.aggregate_planes(
                conn, PRESENCE_PLACES, unit=unit, key=(circle_id, place.place_id, unit),
                occurred_at=at, asserted_at=at, minimum="location",
                identities=persons,
                inputs=(source for source in inputs if source.get("unit") == unit),
                revisions=registration.revisions(),
            )
        values = {
            "circle_id": circle_id, "place_id": place.place_id,
            "name": place.name, "lat": place.lat, "lng": place.lng,
            "radius_m": place.radius_m, "address": place.address,
            "updated_ms": place.updated_ms, "saved_by": place.saved_by,
            "saved_at": place.saved_at, "note": place.note, **planes,
        }
        await conn.execute(pg_insert(PRESENCE_PLACES).values(**values).on_conflict_do_update(
            constraint="uq_presence_places_unit",
            set_={k: v for k, v in values.items() if k not in {"circle_id", "place_id", "unit"}},
        ))

    async def places_for(self, *, circle_id: str, unit: str | None = None) -> list[SavedPlace]:
        """Read the named unit's copy of each saved place, the provider's before a person's, so
        nobody can save a name in front of one the household already has."""
        if not unit:
            return []
        places = PRESENCE_PLACES
        heads = places.alias("unit_places").c
        # Even an unavailable scoped copy displaces the unplaced legacy row.
        has_copy = sa.exists().where(
            heads.circle_id == places.c.circle_id, heads.place_id == places.c.place_id,
            heads.unit == unit,
        )
        in_unit: sa.ColumnElement[bool] = places.c.unit == unit
        if self._registration is not None:
            in_unit = sa.or_(in_unit, sa.and_(places.c.unit.is_(None), ~has_copy))
        stmt = (
            sa.select(places)
            .where(places.c.circle_id == circle_id, places.c.state == "live",
                   in_unit, graph_visible(places, unit=unit))
        )
        async with self._engine.connect() as raw:
            conn = await raw.execution_options(isolation_level="REPEATABLE READ")
            if (now := sql_clock(conn, None)) is not None:
                stmt = stmt.where(places.c.updated_ms <= int(now.timestamp() * 1000))
            rows = (await conn.execute(stmt)).mappings().all()
            unplaced = [row["place_id"] for row in rows if row["unit"] is None]
            legacy = await self._visible_unplaced_places(conn, circle_id, unit, unplaced)
        return [
            SavedPlace(
                circle_id=r["circle_id"],
                place_id=r["place_id"],
                name=r["name"],
                lat=r["lat"],
                lng=r["lng"],
                radius_m=r["radius_m"],
                address=r["address"],
                updated_ms=r["updated_ms"],
                saved_by=r["saved_by"],
                saved_at=r["saved_at"],
                note=r["note"],
            )
            for r in sorted(rows, key=lambda row: (
                row["saved_by"] is not None, row["name"], row["place_id"]))
            if r["unit"] == unit or r["place_id"] in legacy
        ]

    async def _visible_unplaced_places(
        self, conn: AsyncConnection, circle_id: str, unit: str, places: list[str],
    ) -> set[str]:
        if not places or self._registration is None:
            return set()
        placements = await self._registration.scope.circle_placements(circle_id)
        if placements is None or set(placements) != {unit}:
            return set()
        # A later forget still applies when the restored row predates registration.
        keys = sa.values(sa.column("place_id", sa.Text), sa.column("graph_id", sa.Text),
                         name="unplaced_place_list").data([
            (place, aggregate_graph_id(PRESENCE_PLACES.name, (circle_id, place, unit), None))
            for place in places
        ]).c
        return set(await conn.scalars(sa.select(keys.place_id).where(
            ~sa.func.nora_graph_revoked(unit, keys.graph_id),
        )))

    async def prune(self, *, now_ms: int) -> int:
        """Prune fixes older than the configured retention cutoff during sweeps to keep deletion
        work off the collection path.
        """
        cutoff = now_ms - self._retention_days * _MS_PER_DAY
        stmt = sa.delete(PRESENCE_FIXES).where(PRESENCE_FIXES.c.ts < cutoff).returning(
            PRESENCE_FIXES.c.unit, PRESENCE_FIXES.c.person_id, PRESENCE_FIXES.c.ts,
        )
        async with self._engine.begin() as conn:
            rows = (await conn.execute(stmt)).mappings().all()
            coverage: dict[tuple[str, str], tuple[datetime, datetime]] = {}
            for row in rows:
                if row["unit"] is None:
                    continue
                at = cast(datetime, epoch_ms(int(row["ts"])))
                key = row["unit"], row["person_id"]
                first, last = coverage.get(key, (at, at))
                coverage[key] = min(first, at), max(last, at)
            if coverage:
                await conn.execute(sa.insert(EXPIRED_COVERAGE), [
                    {"unit": unit, "source": "presence_fixes", "identity": person,
                     "from": first, "to": last}
                    for (unit, person), (first, last) in coverage.items()
                ])
        return len(rows)

    async def aclose(self) -> None:
        await self._engine.dispose()


def _select_fix() -> sa.Select[Any]:
    return sa.select(
        PRESENCE_FIXES.c.circle_id,
        PRESENCE_FIXES.c.person_id,
        PRESENCE_FIXES.c.ts,
        PRESENCE_FIXES.c.lat,
        PRESENCE_FIXES.c.lng,
        PRESENCE_FIXES.c.accuracy_m,
        PRESENCE_FIXES.c.is_driving,
        PRESENCE_FIXES.c.battery,
        PRESENCE_FIXES.c.address,
        PRESENCE_FIXES.c.speed_kmh,
        PRESENCE_FIXES.c.wire_state,
        PRESENCE_FIXES.c.recorded_at,
    )


def _row_to_fix(row: Any) -> PresenceFix:
    return PresenceFix(
        circle_id=row.circle_id,
        person_id=row.person_id,
        ts=row.ts,
        lat=row.lat,
        lng=row.lng,
        wire_state=WireState(row.wire_state),
        recorded_at=row.recorded_at,
        accuracy_m=row.accuracy_m,
        is_driving=None if row.is_driving is None else bool(row.is_driving),
        battery=row.battery,
        address=row.address,
        speed_kmh=row.speed_kmh,
    )


async def read_member_states(
    conn: AsyncConnection,
    keys: Sequence[tuple[str, str, str]],
    out: dict[str, dict[str, WireState]],
) -> None:
    """Put each `(person, circle, stored id)` key's newest sharing state in `out`."""
    s_in = (
        sa.func.unnest(
            sa.cast(sa.bindparam("s_canonical", [c for c, _, _ in keys], type_=_TEXTS), _TEXTS),
            sa.cast(sa.bindparam("s_circle", [ci for _, ci, _ in keys], type_=_TEXTS), _TEXTS),
            sa.cast(sa.bindparam("s_member", [m for _, _, m in keys], type_=_TEXTS), _TEXTS),
        )
        .table_valued("canonical", "circle_id", "person_id")
        .render_derived(name="s_in")
    )
    m = PRESENCE_MEMBER_STATE.c
    stmt = (
        sa.select(s_in.c.canonical, m.circle_id, m.state)
        .select_from(
            s_in.join(
                PRESENCE_MEMBER_STATE,
                sa.and_(m.circle_id == s_in.c.circle_id, m.person_id == s_in.c.person_id),
            )
        )
        .ext(distinct_on(s_in.c.canonical, m.circle_id))
        .order_by(s_in.c.canonical, m.circle_id, m.at_ms.desc(), m.id.desc())
    )
    if (now := sql_clock(conn, None)) is not None:
        stmt = stmt.where(m.at_ms <= int(now.timestamp() * 1000))
    for row in (await conn.execute(stmt)).all():
        out[row.canonical][row.circle_id] = WireState(row.state)


async def _read_admitted_fixes(
    conn: AsyncConnection,
    keys: Sequence[tuple[str, str, str, str]],
    out: dict[str, dict[str, PresenceFix]],
) -> None:
    f_in = (
        sa.func.unnest(
            sa.cast(
                sa.bindparam("f_canonical", [c for c, _, _, _ in keys], type_=_TEXTS), _TEXTS,
            ),
            sa.cast(
                sa.bindparam("f_circle", [ci for _, ci, _, _ in keys], type_=_TEXTS), _TEXTS,
            ),
            sa.cast(
                sa.bindparam("f_member", [m for _, _, m, _ in keys], type_=_TEXTS), _TEXTS,
            ),
            sa.cast(sa.bindparam("f_unit", [u for _, _, _, u in keys], type_=_TEXTS), _TEXTS),
        )
        .table_valued("canonical", "circle_id", "person_id", "unit")
        .render_derived(name="f_in")
    )
    f = PRESENCE_FIXES.c
    latest = (
        sa.select(
            f.id, f.circle_id, f.person_id, f.ts,
            f.lat, f.lng, f.accuracy_m, f.is_driving, f.wire_state, f.recorded_at,
        )
        .where(
            f.circle_id == f_in.c.circle_id,
            f.person_id == f_in.c.person_id,
            f.unit.is_not(None),
            f.unit == f_in.c.unit,
            admitted_fix(),
            graph_visible(PRESENCE_FIXES),
            fixes_at_clock(conn),
        )
        .order_by(f.ts.desc(), f.id.desc())
        .limit(1)
        .lateral("latest_fix")
    )
    stmt = (
        sa.select(
            f_in.c.canonical, latest.c.circle_id, latest.c.person_id, latest.c.ts,
            latest.c.lat, latest.c.lng, latest.c.accuracy_m, latest.c.is_driving,
            latest.c.wire_state, latest.c.recorded_at,
        )
        .select_from(f_in.join(latest, sa.true()))
        .ext(distinct_on(f_in.c.canonical, latest.c.circle_id))
        .order_by(f_in.c.canonical, latest.c.circle_id, latest.c.ts.desc(), latest.c.id.desc())
    )
    for row in (await conn.execute(stmt)).all():
        out[row.canonical][row.circle_id] = PresenceFix(
            circle_id=row.circle_id,
            person_id=row.person_id,
            ts=row.ts,
            lat=row.lat,
            lng=row.lng,
            wire_state=WireState(row.wire_state),
            recorded_at=row.recorded_at,
            accuracy_m=row.accuracy_m,
            is_driving=None if row.is_driving is None else bool(row.is_driving),
        )
