"""Saved places in Postgres: those people saved for their unit, and the provider's as the collector
keeps them. A change to a unit's place, its record and its notice commit together."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Collection, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.mobility import DerivedPlace
from nora.domain.presence import WireState
from nora.domain.rollup import NoRollupBuildError
from nora.infra.sql.changes import publish
from nora.infra.sql.engine import reading
from nora.infra.sql.mobility import SqlMobilityStore
from nora.infra.sql.presence import PresenceStore, read_member_states
from nora.infra.sql.schema_unit_place import PLACE_OPERATION, UNIT_PLACE
from nora.location.domain.places import place_handle
from nora.location.domain.positions import SHARING_STATES
from nora.location.domain.saved_places import (
    RADIUS_M,
    CircleScope,
    PlaceAsk,
    PlaceCommitUncertainError,
    PlaceReason,
    PlaceRecord,
    ProvidedPlace,
    Resident,
    UnitPlace,
    name_key,
    unit_place_change,
)

_O, _U = PLACE_OPERATION.c, UNIT_PLACE.c


class _RepeatedError(Exception):
    """The operation was already recorded, so what this attempt wrote is rolled back."""

    def __init__(self, earlier: PlaceRecord) -> None:
        super().__init__("repeated")
        self.earlier = earlier


def _uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


def _utc(at: datetime) -> datetime:
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def _place(row: Any) -> UnitPlace:
    return UnitPlace(
        id=row.id, unit=row.unit, name=row.name, lat=row.lat, lng=row.lng, radius_m=row.radius_m,
        note=row.note, saved_by=row.saved_by, saved_at=_utc(row.saved_at), revision=row.revision)


def _record(row: Any) -> PlaceRecord:
    return PlaceRecord(
        actor=row.actor, id=str(row.id), kind=row.kind, digest=row.digest, outcome=row.outcome,
        reason=row.reason, subject=row.subject, revision=row.revision,
        recorded_at=_utc(row.recorded_at))


async def _recorded(
    conn: AsyncConnection, actor: str, operation_id: str,
) -> PlaceRecord | None:
    parsed = _uuid(operation_id)
    if parsed is None:
        return None
    row = (await conn.execute(
        sa.select(PLACE_OPERATION).where(_O.actor == actor, _O.id == parsed))).first()
    return None if row is None else _record(row)


async def _keep(conn: AsyncConnection, record: PlaceRecord) -> None:
    """Keep `record`; one already under its identity, waiting for a rival's, stands instead."""
    kept = await conn.execute(pg_insert(PLACE_OPERATION).values(
        actor=record.actor, id=UUID(record.id), kind=record.kind, subject=record.subject,
        revision=record.revision, digest=record.digest, outcome=record.outcome,
        reason=record.reason, recorded_at=record.recorded_at,
    ).on_conflict_do_nothing(index_elements=["actor", "id"]).returning(_O.id))
    if kept.first() is not None:
        return
    earlier = await _recorded(conn, record.actor, record.id)
    if earlier is None:
        raise RuntimeError("an operation record is neither kept nor there")
    raise _RepeatedError(earlier)


def _done(
    actor: str, ask: PlaceAsk, *, subject: str | None, revision: int | None,
) -> PlaceRecord:
    return PlaceRecord(
        actor=actor, id=ask.id, kind=ask.kind, digest=ask.digest(), outcome="complete",
        subject=subject, revision=revision, recorded_at=datetime.now(UTC))


def _not_done(record: PlaceRecord, reason: PlaceReason, revision: int | None) -> PlaceRecord:
    return replace(record, outcome="rejected", reason=reason, revision=revision)


def _homes(places: Iterable[DerivedPlace]) -> list[tuple[str, str]]:
    """The saved places among them that are a home, each with whose."""
    return [(place.saved_place_id, place.subject_id) for place in places
            if place.kind == "home" and place.saved_place_id is not None]


class SqlPlaceStore:
    """Satisfies `nora.location.domain.saved_places.PlaceStore`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine, self._reads = engine, reading(engine)
        # Without a registration a read is the unit's own rows alone and asks nobody's access,
        # which could wait for a writer.
        self._presence = PresenceStore(engine)
        self._mobility = SqlMobilityStore(engine)

    @asynccontextmanager
    async def _change(self) -> AsyncGenerator[AsyncConnection, None]:
        async with self._engine.connect() as conn:
            trans = await conn.begin()
            try:
                yield conn
            except BaseException:
                await trans.rollback()
                raise
            try:
                await trans.commit()
            except Exception as exc:
                raise PlaceCommitUncertainError("place commit outcome unknown") from exc

    async def provided(self, scopes: frozenset[CircleScope]) -> tuple[ProvidedPlace, ...]:
        # Nora's own read, once for each circle: what she resolves a name among is what is shown.
        return tuple([
            ProvidedPlace(circle_id=circle, unit=unit, place_id=place.place_id, name=place.name,
                          lat=place.lat, lng=place.lng, radius_m=place.radius_m)
            for circle, unit in sorted(scopes)
            for place in await self._presence.places_for(circle_id=circle, unit=unit)])

    async def of_units(self, units: frozenset[str]) -> tuple[UnitPlace, ...]:
        if not units:
            return ()
        async with self._reads.connect() as conn:
            rows = await conn.execute(
                sa.select(UNIT_PLACE).where(_U.unit.in_(sorted(units))).order_by(_U.id))
        return tuple(_place(row) for row in rows)

    async def homes_of(
        self, residents: Mapping[CircleScope, tuple[Resident, ...]],
    ) -> Mapping[tuple[CircleScope, str], frozenset[str]]:
        homes: dict[tuple[CircleScope, str], set[str]] = {}
        known: dict[str, set[str]] = {}
        for scope, people in residents.items():
            known.setdefault(scope[1], set()).update(
                subject for person in people for subject in person.identity_ids)
        learned: dict[tuple[str, str], set[str]] = {}
        try:
            for unit, subjects in sorted(known.items()):
                for place_id, subject in _homes(
                        await self._mobility.for_audience(unit).places_for_subjects(subjects)):
                    learned.setdefault((unit, subject), set()).add(place_id)
        except NoRollupBuildError:
            return {}  # Nothing is learned yet, so no place is anybody's home.
        # Asked last: somebody who stopped sharing while homes were read is told of by nobody.
        sharing = await self._sharing(residents)
        for scope, people in residents.items():
            for person in people:
                if (person.person_id, scope[0]) in sharing:
                    for subject in person.identity_ids:
                        for place_id in learned.get((scope[1], subject), ()):
                            homes.setdefault((scope, place_id), set()).add(person.person_id)
        return {key: frozenset(people) for key, people in homes.items()}

    async def lived_at(self, subjects: Collection[str]) -> frozenset[str]:
        # Without an audience: a unit just joined has yet to learn what another knows.
        return frozenset(
            place_id for place_id, _ in _homes(await self._mobility.places_for_subjects(subjects)))

    async def _sharing(
        self, residents: Mapping[CircleScope, tuple[Resident, ...]],
    ) -> frozenset[tuple[str, str]]:
        """Who shares their location in which circle now, by their newest recorded state."""
        keys = sorted({(person.person_id, circle, known)
                       for (circle, _), people in residents.items()
                       for person in people for known in person.identity_ids})
        states: dict[str, dict[str, WireState]] = {person: {} for person, _, _ in keys}
        if keys:
            async with self._reads.connect() as conn:
                await read_member_states(conn, keys, states)
        return frozenset((person, circle) for person, by_circle in states.items()
                         for circle, state in by_circle.items() if state in SHARING_STATES)

    async def recorded(self, actor: str, operation_id: str) -> PlaceRecord | None:
        async with self._reads.connect() as conn:
            return await _recorded(conn, actor, operation_id)

    async def reject(self, record: PlaceRecord) -> PlaceRecord:
        try:
            async with self._change() as conn:
                await _keep(conn, record)
        except _RepeatedError as repeated:
            return repeated.earlier
        return record

    async def save(self, actor: str, ask: PlaceAsk) -> PlaceRecord:
        unit, name = ask.unit or "", ask.name or ""
        place = place_handle(unit, str(uuid4()))
        record = _done(actor, ask, subject=place, revision=1)
        try:
            async with self._change() as conn:
                saved = await conn.execute(pg_insert(UNIT_PLACE).values(
                    id=place, unit=unit, name=name, name_key=name_key(name), lat=ask.lat,
                    lng=ask.lng, radius_m=ask.radius_m or RADIUS_M, note=ask.note,
                    saved_by=actor, saved_at=record.recorded_at, revision=1,
                ).on_conflict_do_nothing(constraint="uq_unit_place_name").returning(_U.id))
                if saved.first() is None:
                    record = replace(_not_done(record, "name_taken", None), subject=None)
                else:
                    await publish(conn, unit_place_change(unit))
                await _keep(conn, record)
        except _RepeatedError as repeated:
            return repeated.earlier
        return record

    async def alter(self, actor: str, ask: PlaceAsk, unit: str) -> PlaceRecord:
        try:
            async with self._change() as conn:
                record = await self._altered(conn, actor, ask, unit)
                if record.outcome == "complete":
                    await publish(conn, unit_place_change(unit))
                await _keep(conn, record)
        except _RepeatedError as repeated:
            return repeated.earlier
        return record

    async def _altered(
        self, conn: AsyncConnection, actor: str, ask: PlaceAsk, unit: str,
    ) -> PlaceRecord:
        """Apply the change to the place as the actor saw it, and say how that ended."""
        record = _done(actor, ask, subject=ask.subject, revision=None)
        this = (_U.id == ask.subject, _U.unit == unit)
        revision = await conn.scalar(sa.select(_U.revision).where(*this).with_for_update())
        if revision is None:
            return _not_done(record, "no_such_place", None)
        if revision != ask.revision:
            return _not_done(record, "stale_revision", revision)
        if ask.kind == "remove_place":
            await conn.execute(sa.delete(UNIT_PLACE).where(*this))
            return record
        name = ask.name or ""
        try:
            async with conn.begin_nested():
                await conn.execute(sa.update(UNIT_PLACE).where(*this).values(
                    name=name, name_key=name_key(name), revision=revision + 1))
        except IntegrityError as exc:
            if "uq_unit_place_name" not in str(exc.orig):
                raise
            return _not_done(record, "name_taken", revision)
        return replace(record, revision=revision + 1)
