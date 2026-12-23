"""Saved places in Postgres, in the table the collector keeps the provider's in: one a person
saves is found by Nora's own place resolution as soon as it is committed. A change, its record and
its notice commit together."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.presence import SavedPlace, WireState
from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.changes import publish
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.infra.sql.mobility import current_build_id
from nora.infra.sql.presence import PresenceStore, read_member_states
from nora.infra.sql.schema import PRESENCE_DERIVED_PLACES, PRESENCE_PLACES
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

_P, _O, _D = PRESENCE_PLACES.c, PLACE_OPERATION.c, PRESENCE_DERIVED_PLACES.c


def _uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


def _place(row: Mapping[str, Any]) -> StoredPlace:
    return StoredPlace(
        circle_id=row["circle_id"], unit=row["unit"], place_id=row["place_id"],
        name=row["name"], lat=row["lat"], lng=row["lng"], radius_m=row["radius_m"],
        revision=row["updated_ms"], saved_by=row["saved_by"],
        saved_at=row["saved_at"], note=row["note"])


def _record(row: Any) -> PlaceRecord:
    at = row.recorded_at
    return PlaceRecord(
        actor=row.actor, id=str(row.id), kind=row.kind, digest=row.digest, outcome=row.outcome,
        reason=row.reason, subject=row.subject, revision=row.revision,
        recorded_at=at if at.tzinfo is not None else at.replace(tzinfo=UTC))


def _live(scopes: frozenset[PlaceScope]) -> sa.Select[Any]:
    return sa.select(PRESENCE_PLACES).where(
        sa.tuple_(_P.circle_id, _P.unit).in_(sorted(scopes)), _P.state == "live",
        graph_visible(PRESENCE_PLACES))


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
        self._registration = registration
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
        if not scopes:
            return ()
        async with self._engine.connect() as conn:
            rows = (await conn.execute(_live(scopes))).mappings().all()
        return tuple(_place(dict(row)) for row in rows)

    async def homes(
        self, residents: Mapping[PlaceScope, tuple[Resident, ...]],
    ) -> Mapping[tuple[PlaceScope, str], frozenset[str]]:
        owners = {known: person.person_id for people in residents.values()
                  for person in people for known in person.identity_ids}
        if not owners:
            return {}
        # Until a build is current nothing is learned, so no place is anybody's home yet.
        learned = sa.select(_D.unit, _D.subject_id, _D.saved_place_id).where(
            _D.subject_id.in_(sorted(owners)), _D.unit.in_(sorted({u for _, u in residents})),
            _D.source_kind == "home", _D.saved_place_id.is_not(None),
            _D.build_id == current_build_id(), _D.state == "live", _D.graph_id.is_not(None),
            graph_visible(PRESENCE_DERIVED_PLACES),
            ~aggregate_unavailable(PRESENCE_DERIVED_PLACES))
        keys = sorted({(person.person_id, circle, known)
                       for (circle, _), people in residents.items()
                       for person in people for known in person.identity_ids})
        states: dict[str, dict[str, WireState]] = {person: {} for person in owners.values()}
        async with self._engine.connect() as conn:
            rows = (await conn.execute(learned)).all()
            if rows:
                await read_member_states(conn, keys, states)
        homes: dict[tuple[PlaceScope, str], set[str]] = {}
        for scope, people in residents.items():
            sharing = {p.person_id for p in people
                       if states[p.person_id].get(scope[0]) in SHARING_STATES}
            for row in rows:
                if row.unit == scope[1] and owners[row.subject_id] in sharing:
                    homes.setdefault((scope, row.saved_place_id), set()).add(
                        owners[row.subject_id])
        return {key: frozenset(people) for key, people in homes.items()}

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
        ask = change.ask
        async with self._change() as conn:
            row = await self._own_row(conn, change)
            found = None if row is None else _place(row)
            outcome, reason = may_alter(change, found)
            now = datetime.now(UTC)
            revision = None if found is None or reason == "not_yours" else found.revision
            if outcome == "complete" and found is not None and ask.kind == "rename_place":
                revision = max(int(now.timestamp() * 1000), found.revision + 1)
            record = PlaceRecord(
                actor=change.actor, id=ask.id, kind=ask.kind, digest=change.digest,
                outcome=outcome, reason=reason, subject=ask.subject, recorded_at=now,
                revision=None if outcome == "complete" and ask.kind == "remove_place"
                else revision)
            if (earlier := await _keep(conn, record)) is not None:
                return earlier
            if outcome != "complete" or row is None or found is None or revision is None:
                return record
            if ask.kind == "remove_place":
                await self._presence.drop_place(conn, row)
            else:
                renamed = SavedPlace(
                    circle_id=found.circle_id, place_id=found.place_id, name=ask.name or "",
                    lat=found.lat, lng=found.lng, radius_m=found.radius_m, note=found.note,
                    saved_by=found.saved_by, saved_at=found.saved_at,
                    updated_ms=revision)
                await self._presence.write_place(
                    conn, found.circle_id, found.unit, renamed, (), tuple(row["identities"]))
            await publish(conn, place_change(*found.scope))
        return record

    async def _own_row(
        self, conn: AsyncConnection, change: PlaceChange,
    ) -> Mapping[str, Any] | None:
        """The live place the operation names, within the actor's reach, held for the change."""
        if not change.reach:
            return None
        rows = (await conn.execute(_live(frozenset(change.reach)))).mappings().all()
        named = [row for row in rows
                 if place_handle(row["circle_id"], row["place_id"]) == change.ask.subject]
        if not named:
            return None
        row = min(named, key=lambda r: r["unit"])
        held = await conn.execute(_live(frozenset({(row["circle_id"], row["unit"])})).where(
            _P.place_id == row["place_id"]).with_for_update())
        locked = held.mappings().first()
        return None if locked is None else dict(locked)
