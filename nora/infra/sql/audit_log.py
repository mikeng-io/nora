"""The audit log written: the runs of a process, their entries with all that belongs to them, and
how entries are closed for a run that is gone and deleted by their age. It is read by
`audit_log_reads`."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DataError, IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.audit_log import Counts, Ending, Entry, Part, declared, new_id
from nora.domain.values import parse_uuid
from nora.infra.sql.one_pass import came_of, looked_at, woke_by
from nora.infra.sql.schema_audit_log import (
    AUDIT_LOG,
    AUDIT_LOG_COUNT,
    AUDIT_LOG_TARGET,
    AUDIT_LOG_USAGE,
    SERVICE_INSTANCE,
)
from nora.infra.sql.schema_managed import MANAGED_PERSON
from nora.infra.sql.schema_registry import PLATFORM_ADDRESS, RESOURCE, ROOM

log = logging.getLogger("nora.infra.sql.audit_log")

#: How long a run may give no sign before another closes what it left. A release takes minutes, and
#: a run gives a sign each minute.
NO_SIGN_FOR = timedelta(minutes=20)
#: How many old entries one transaction deletes.
_BATCH = 5000


@dataclass(slots=True)
class Written:
    """An entry to be written: `new` where its row is not there yet."""

    entry: Entry
    new: bool = True
    ending: Ending | None = None


@dataclass(frozen=True, slots=True)
class Lost:
    """What could not be kept: whole entries, and entries whose larger one is not there."""

    entries: int = 0
    wholes: int = 0


class SqlAuditLog:
    """One run of one process. Every method raises when it cannot do what it says."""

    def __init__(self, engine: AsyncEngine, service: str, version: str) -> None:
        self._engine, self.id = engine, new_id()
        self._run = {"id": self.id, "service": service, "version": version}

    async def sign(self) -> None:
        """Say that this run goes on. The first sign is its beginning."""
        async with self._engine.begin() as conn:
            await self._sign(conn)

    async def _sign(self, conn: AsyncConnection) -> None:
        await conn.execute(pg_insert(SERVICE_INSTANCE).values(self._run).on_conflict_do_update(
            index_elements=[SERVICE_INSTANCE.c.id],
            set_={"last_sign_at": sa.func.clock_timestamp()}))

    async def end_run(self) -> None:
        """Say that this run ended in order, and close what it leaves open."""
        async with self._engine.begin() as conn:
            await self._sign(conn)
            now = sa.func.clock_timestamp()
            await conn.execute(sa.update(SERVICE_INSTANCE).where(
                SERVICE_INSTANCE.c.id == self.id).values(ended_at=now))
            await conn.execute(sa.update(AUDIT_LOG).where(
                AUDIT_LOG.c.service_instance_id == self.id, AUDIT_LOG.c.status.is_(None),
            ).values(status="failure", status_code="restart",
                     ended_at=sa.func.greatest(now, AUDIT_LOG.c.began_at)))

    async def close_left(self) -> int:
        """Close the entries of every other run that ended or gave no sign for its time. Only the
        main process may: the rest end what their own login wrote."""
        async with self._engine.begin() as conn:
            return await conn.scalar(sa.select(
                sa.func.audit_log_close_left(NO_SIGN_FOR, self.id))) or 0

    async def forget_old(self) -> int:
        """Delete the entries that are older than they are kept."""
        gone = 0
        while True:
            async with self._engine.begin() as conn:
                batch = await conn.scalar(sa.select(sa.func.audit_log_forget_old(_BATCH))) or 0
            gone += batch
            if batch < _BATCH:
                return gone

    async def write(self, rows: Sequence[Written]) -> Lost:
        """Write these in their order. One that the database refuses costs itself alone."""
        try:
            return await self._write(rows)
        except (IntegrityError, DataError) as exc:
            if len(rows) == 1:
                log.error("an entry was refused: %s (%s)", rows[0].entry.kind.name, _rule(exc))
                return Lost(entries=1)
        alone = [await self.write([row]) for row in rows]
        return Lost(sum(one.entries for one in alone), sum(one.wholes for one in alone))

    async def _write(self, rows: Sequence[Written]) -> Lost:
        async with self._engine.begin() as conn:
            await self._sign(conn)
            wholes = await self._insert(conn, [row for row in rows if row.new])
            there = {row.entry.id for row in rows if row.new}
            for row in rows:
                if not row.new and row.ending is not None and (await conn.execute(
                    sa.update(AUDIT_LOG).where(AUDIT_LOG.c.id == row.entry.id).values(
                        _ended(row)))).rowcount:
                    there.add(row.entry.id)
            for row in rows:
                if row.entry.id in there and (counts := await _counts(conn, row)):
                    # What was counted at its beginning is not counted again at its end.
                    await conn.execute(pg_insert(AUDIT_LOG_COUNT).on_conflict_do_nothing(), [
                        {"entry_id": row.entry.id, "part": part, "sort": sort, "n": n}
                        for (part, sort), n in counts.items()])
        return Lost(len({row.entry.id for row in rows} - there), wholes)

    async def _insert(self, conn: AsyncConnection, new: Sequence[Written]) -> int:
        """Write new entries, and tell how many are without the larger one they are part of."""
        if not new:
            return 0
        entries = [row.entry for row in new]
        units, rooms = await _places(conn, entries)
        written = (await conn.execute(sa.insert(AUDIT_LOG).values(
            [self._row(row, units, rooms) for row in new],
        ).returning(AUDIT_LOG.c.id, AUDIT_LOG.c.parent_id))).all()
        if targets := [{"entry_id": entry.id, "position": 1, "role": "target",
                        "type": entry.kind.of,
                        "name": entry.target if entry.object_id is None else None,
                        "object_id": entry.object_id}
                       for entry in entries
                       if entry.kind.of and (entry.target or entry.object_id)
                       ] + [_through(entry.id, entry.through)
                            for entry in entries if entry.through is not None]:
            await conn.execute(sa.insert(AUDIT_LOG_TARGET), targets)
        if used := [{"entry_id": entry.id, **asdict(entry.usage)}
                    for entry in entries if entry.usage is not None]:
            await conn.execute(sa.insert(AUDIT_LOG_USAGE), used)
        parts = {entry.id for entry in entries if entry.parent is not None}
        return sum(row.id in parts and row.parent_id is None for row in written)

    def _row(
        self, row: Written, units: Mapping[str, UUID], rooms: Mapping[tuple[str, str], _Room],
    ) -> dict[str, Any]:
        entry, place = row.entry, row.entry.place
        room = rooms.get(place.room) if place.room is not None else None
        # A room whose row still says another unit names no room: its entry would go to that one.
        room = room if room is not None and room.unit == place.unit else None
        unit = units.get(place.unit) if place.unit is not None else None
        return {
            "id": entry.id, "service_instance_id": self.id, "kind": entry.kind.name,
            "actor": entry.actor, "cause": entry.cause, "unit_id": unit,
            "person_id": None if entry.person is None else sa.select(MANAGED_PERSON.c.id).where(
                MANAGED_PERSON.c.person_id == entry.person).scalar_subquery(),
            "room_id": room.id if room is not None else None,
            "unplaced": place.unit is not None and unit is None,
            "parent_id": entry.parent, "pass_id": entry.pass_id,
            "trace_id": entry.trace_id, "span_id": entry.span_id, **_ended(row)}


def _through(entry: UUID, sign_in: str) -> dict[str, Any]:
    """The client sign-in something was done through, by the id its issuer gave it."""
    known = parse_uuid(sign_in)
    return {"entry_id": entry, "position": 2, "role": "related", "type": "client_sign_in",
            "name": declared(sign_in) if known is None else None, "object_id": known}


class _Room(NamedTuple):
    id: UUID
    unit: str


async def _places(
    conn: AsyncConnection, entries: Sequence[Entry],
) -> tuple[dict[str, UUID], dict[tuple[str, str], _Room]]:
    """The ids of the units and rooms these name, of those that are on record."""
    slugs = {entry.place.unit for entry in entries if entry.place.unit is not None}
    natives = {entry.place.room[1] for entry in entries if entry.place.room is not None}
    units = {} if not slugs else dict((await conn.execute(
        sa.select(RESOURCE.c.slug, RESOURCE.c.id).where(
            RESOURCE.c.kind == "unit", RESOURCE.c.slug.in_(slugs)))).all())
    address, unit = PLATFORM_ADDRESS.c, RESOURCE.alias("unit_of_room").c
    rooms = () if not natives else (await conn.execute(
        sa.select(address.platform, address.native_id, ROOM.c.id, unit.slug)
        .join_from(PLATFORM_ADDRESS, ROOM, ROOM.c.id == address.room_id)
        .join(unit.id.table, unit.id == ROOM.c.unit_id)
        .where(address.use == "room", address.native_id.in_(natives)))).all()
    return units, {(row.platform, row.native_id): _Room(row.id, row.slug) for row in rooms}


def _ended(row: Written) -> dict[str, Any]:
    """How it ended: where the clock was set back meanwhile, at the moment it began."""
    ending = row.ending
    if ending is None:
        return dict.fromkeys(("ended_at", "duration_ms", "status", "status_code", "error_type"))
    began = datetime.fromtimestamp((row.entry.id.int >> 80) / 1000, UTC)
    return {"ended_at": max(ending.at, began), "duration_ms": ending.duration_ms,
            "status": ending.status, "status_code": ending.reason, "error_type": ending.error}


async def _counts(conn: AsyncConnection, row: Written) -> Counts:
    """What was counted, and of a pass what the records tell of it at this moment."""
    entry, ending = row.entry, row.ending
    counts = dict(entry.counts if row.new else {}) | dict(ending.counts if ending else {})
    unit, pass_id = entry.place.unit, entry.pass_id
    if unit is None or pass_id is None:
        return counts
    found: list[tuple[Part, dict[str, int]]] = []
    try:
        async with conn.begin_nested():
            if row.new and not any(part == "woke" for part, _ in counts):
                found.append(("woke", await woke_by(conn, pass_id)))
            if ending is not None:
                if ending.shown:
                    found.append(("saw", await looked_at(conn, unit, ending.shown)))
                found.append(("came", await came_of(conn, unit, pass_id)))
    except SQLAlchemyError as exc:
        log.error("a pass was entered without its numbers (%s)", type(exc).__name__)
        return counts
    return counts | {(part, sort): n for part, some in found for sort, n in some.items()}


def _rule(exc: IntegrityError | DataError) -> str:
    """The rule that refused it. The error's own text would quote the row."""
    return getattr(getattr(exc.orig, "__cause__", None), "constraint_name", None) or (
        type(exc).__name__)
