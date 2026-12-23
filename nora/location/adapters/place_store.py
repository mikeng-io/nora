"""Saved places in Postgres, in the table the collector keeps the provider's in: one a person
saves is found by Nora's own place resolution as soon as it is committed. A change, its record and
its notice commit together."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Iterable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.presence import SavedPlace, WireState
from nora.domain.rollup import NoRollupBuildError
from nora.infra.sql.changes import publish
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.infra.sql.mobility import SqlMobilityStore
from nora.infra.sql.presence import PresenceStore, read_member_states
from nora.infra.sql.schema_place_operation import PLACE_OPERATION
from nora.location.domain.places import place_handle
from nora.location.domain.positions import SHARING_STATES
from nora.location.domain.saved_places import (
    RADIUS_M,
    PlaceChange,
    PlaceCommitUncertainError,
    PlaceRecord,
    PlaceScope,
    Resident,
    StoredPlace,
    may_alter,
    place_change,
)

_O = PLACE_OPERATION.c
#: How often a change starts over when its place moved between the read and the write.
_TRIES = 3


class _MovedError(Exception):
    """The place no longer stands as it was read, so the change is rolled back."""


def _uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


def _place(place: SavedPlace, unit: str) -> StoredPlace:
    return StoredPlace(
        circle_id=place.circle_id, unit=unit, place_id=place.place_id, name=place.name,
        lat=place.lat, lng=place.lng, radius_m=place.radius_m, revision=place.updated_ms,
        saved_by=place.saved_by, saved_at=place.saved_at, note=place.note)


def _record(row: Any) -> PlaceRecord:
    at = row.recorded_at
    return PlaceRecord(
        actor=row.actor, id=str(row.id), kind=row.kind, digest=row.digest, outcome=row.outcome,
        reason=row.reason, subject=row.subject, revision=row.revision,
        recorded_at=at if at.tzinfo is not None else at.replace(tzinfo=UTC))


async def _recorded(
    conn: AsyncConnection, actor: str, operation_id: str,
) -> PlaceRecord | None:
    parsed = _uuid(operation_id)
    if parsed is None:
        return None
    row = (await conn.execute(
        sa.select(PLACE_OPERATION).where(_O.actor == actor, _O.id == parsed))).first()
    return None if row is None else _record(row)


async def _keep(conn: AsyncConnection, record: PlaceRecord) -> PlaceRecord | None:
    """Keep `record`, or return the one already under its identity, waiting for a rival's."""
    kept = await conn.execute(pg_insert(PLACE_OPERATION).values(
        actor=record.actor, id=UUID(record.id), kind=record.kind, subject=record.subject,
        revision=record.revision, digest=record.digest, outcome=record.outcome,
        reason=record.reason, recorded_at=record.recorded_at,
    ).on_conflict_do_nothing(index_elements=["actor", "id"]).returning(_O.id))
    if kept.first() is not None:
        return None
    earlier = await _recorded(conn, record.actor, record.id)
    if earlier is None:
        raise RuntimeError("an operation record is neither kept nor there")
    return earlier


class SqlPlaceStore:
    """Satisfies `nora.location.domain.saved_places.PlaceStore`."""

    def __init__(self, engine: AsyncEngine, registration: SqlItemRegistration) -> None:
        self._engine = engine
        # Without the registration a read is the unit's own rows alone and asks nobody's access,
        # which could wait for a writer.
        self._held = PresenceStore(engine)
        self._mobility = SqlMobilityStore(engine)
        self._presence = PresenceStore(
            engine, registration=registration, aggregate_graph=SqlCognitiveGraph(engine))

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

    async def places(self, scopes: frozenset[PlaceScope]) -> tuple[StoredPlace, ...]:
        return tuple([place for _, place in await self._read(scopes)])

    async def _read(
        self, scopes: Iterable[PlaceScope],
    ) -> list[tuple[SavedPlace, StoredPlace]]:
        # Nora's own read, once for each circle: what she resolves a name among is what is shown.
        return [(place, _place(place, unit)) for circle, unit in sorted(scopes)
                for place in await self._held.places_for(circle_id=circle, unit=unit)]

    async def homes_of(
        self, residents: Mapping[PlaceScope, tuple[Resident, ...]],
    ) -> Mapping[tuple[PlaceScope, str], frozenset[str]]:
        sharing = await self._sharing(residents)
        learned: dict[tuple[str, str], frozenset[str]] = {}
        homes: dict[tuple[PlaceScope, str], set[str]] = {}
        try:
            for scope, people in residents.items():
                for person in people:
                    if (person.person_id, scope[0]) not in sharing:
                        continue
                    key = (scope[1], person.person_id)
                    if key not in learned:
                        learned[key] = await self._homes_of(scope[1], person)
                    for place_id in learned[key]:
                        homes.setdefault((scope, place_id), set()).add(person.person_id)
        except NoRollupBuildError:
            return {}  # Nothing is learned yet, so no place is anybody's home.
        return {key: frozenset(people) for key, people in homes.items()}

    async def _homes_of(self, unit: str, person: Resident) -> frozenset[str]:
        mobility = self._mobility.for_audience(unit)
        return frozenset([
            place.saved_place_id for known in person.identity_ids
            for place in await mobility.places_for_subject(subject_id=known)
            if place.kind == "home" and place.saved_place_id is not None])

    async def _sharing(
        self, residents: Mapping[PlaceScope, tuple[Resident, ...]],
    ) -> frozenset[tuple[str, str]]:
        """Who shares their location in which circle now, by their newest recorded state."""
        keys = sorted({(person.person_id, circle, known)
                       for (circle, _), people in residents.items()
                       for person in people for known in person.identity_ids})
        states: dict[str, dict[str, WireState]] = {person: {} for person, _, _ in keys}
        if keys:
            async with self._engine.connect() as conn:
                await read_member_states(conn, keys, states)
        return frozenset((person, circle) for person, by_circle in states.items()
                         for circle, state in by_circle.items() if state in SHARING_STATES)

    async def operation(self, actor: str, operation_id: str) -> PlaceRecord | None:
        async with self._engine.connect() as conn:
            return await _recorded(conn, actor, operation_id)

    async def reject(self, record: PlaceRecord) -> PlaceRecord:
        async with self._change() as conn:
            return await _keep(conn, record) or record

    async def save(self, change: PlaceChange, scope: PlaceScope) -> PlaceRecord:
        circle, unit = scope
        now, ask = datetime.now(UTC), change.ask
        place = SavedPlace(
            circle_id=circle, place_id=str(uuid4()), name=ask.name or "", lat=ask.lat or 0.0,
            lng=ask.lng or 0.0, radius_m=ask.radius_m or RADIUS_M, note=ask.note,
            saved_by=change.actor, saved_at=now, updated_ms=int(now.timestamp() * 1000))
        record = PlaceRecord(
            actor=change.actor, id=ask.id, kind=ask.kind, digest=change.digest,
            outcome="complete", subject=place_handle(circle, place.place_id),
            revision=place.updated_ms, recorded_at=now)
        async with self._change() as conn:
            if (earlier := await _keep(conn, record)) is not None:
                return earlier
            await self._presence.write_place(
                conn, circle, unit, place, (), tuple(sorted(change.reach[scope])))
            await publish(conn, place_change(circle, unit))
        return record

    async def alter(self, change: PlaceChange) -> PlaceRecord:
        for _ in range(_TRIES):
            record = await self._alter(change)
            if record is not None:
                return record
        raise RuntimeError("the place kept changing while it was altered")

    async def _alter(self, change: PlaceChange) -> PlaceRecord | None:
        """The record, or None, with nothing kept, when the place moved since it was read."""
        ask, now = change.ask, datetime.now(UTC)
        named = [pair for pair in await self._read(change.reach) if pair[1].id == ask.subject]
        held, found = min(named, key=lambda pair: pair[1].unit) if named else (None, None)
        outcome, reason = may_alter(change, found)
        revision = None if found is None or reason == "not_yours" else found.revision
        after = max(int(now.timestamp() * 1000), (revision or 0) + 1)
        if outcome == "complete":
            revision = after if ask.kind == "rename_place" else None
        record = PlaceRecord(
            actor=change.actor, id=ask.id, kind=ask.kind, digest=change.digest,
            outcome=outcome, reason=reason, subject=ask.subject, revision=revision,
            recorded_at=now)
        try:
            async with self._change() as conn:
                if (earlier := await _keep(conn, record)) is not None:
                    return earlier
                if outcome != "complete" or held is None or found is None:
                    return record
                if not await self._presence.alter_place(
                    conn, found.unit, held, updated_ms=after,
                    name=ask.name if ask.kind == "rename_place" else None,
                ):
                    raise _MovedError
                await publish(conn, place_change(*found.scope))
        except _MovedError:
            return None
        return record
