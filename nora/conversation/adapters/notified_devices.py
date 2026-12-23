"""Notified devices and open portals in Postgres. A line of Nora's owes its person's devices a
notice in the transaction that writes it (`nora.infra.sql.record_insert`); here it is taken up."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.conversation.domain.notified_devices import (
    ADD_DEVICE,
    LATE_SECONDS,
    REMOVE_DEVICE,
    RENEW_DEVICE,
    DeviceKind,
    DeviceOperation,
    NotifiedDevice,
    OwedNotice,
)
from nora.domain.changes import management_notice
from nora.infra.sql.changes import publish
from nora.infra.sql.schema_notified_devices import (
    NOTIFIED_DEVICE,
    NOTIFIED_DEVICE_OPERATION,
    PORTAL_OPEN,
)

_D, _O, _P = NOTIFIED_DEVICE.c, NOTIFIED_DEVICE_OPERATION.c, PORTAL_OPEN.c
_NOW = sa.func.clock_timestamp()


def _in(seconds: float) -> sa.ColumnElement[Any]:
    return _NOW + sa.func.make_interval(0, 0, 0, 0, 0, 0, seconds)


def _looking() -> sa.ColumnElement[bool]:
    return sa.exists().where(_P.person_id == _D.person_id, _P.until > _NOW)


def _operation(row: Any) -> DeviceOperation:
    return DeviceOperation(actor=row.actor, id=row.id, kind=row.kind, digest=row.digest,
                           device=row.device, outcome=row.outcome,
                           recorded_at=row.recorded_at, reason=row.reason)


async def _recorded(
    conn: AsyncConnection, actor: str, operation_id: UUID,
) -> DeviceOperation | None:
    row = (await conn.execute(sa.select(NOTIFIED_DEVICE_OPERATION).where(
        _O.actor == actor, _O.id == operation_id))).first()
    return None if row is None else _operation(row)


async def _alone(conn: AsyncConnection, *names: str) -> None:
    # A broken constraint would put the address into the database's log, so the second waits.
    digests = (hashlib.sha256(f"notified-device:{name}".encode()).digest() for name in names)
    for key in sorted(int.from_bytes(digest[:8], "big", signed=True) for digest in digests):
        await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(key)))


class SqlNotifiedDevices:
    """`NotifiedDevices` for the door, `OwedNotices` for the sender and `StoredSessions` for the
    sweep, over one engine."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def of_person(self, person_id: str) -> tuple[NotifiedDevice, ...]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(_D.id, _D.session_id, _D.label, _D.added_at)
                .where(_D.person_id == person_id).order_by(_D.added_at, _D.id))).all()
        return tuple(NotifiedDevice(r.id, r.session_id, r.label, r.added_at) for r in rows)

    async def operation(self, actor: str, operation_id: UUID) -> DeviceOperation | None:
        async with self._engine.connect() as conn:
            return await _recorded(conn, actor, operation_id)

    async def _once(
        self, actor: str, operation_id: UUID,
        kind: DeviceKind, digest: str, apply: Callable[[AsyncConnection], Awaitable[UUID | None]],
        *, device: UUID | None = None, names: tuple[str, ...] = (),
    ) -> DeviceOperation:
        """The record this identity has, or `apply`'s effect with one, alone with `names`."""
        async with self._engine.begin() as conn:
            await _alone(conn, f"{actor}:{operation_id}", *names)
            held = await _recorded(conn, actor, operation_id)
            if held is not None:
                return held
            changed = await apply(conn)
            if changed is not None:
                await publish(conn, management_notice("notified-devices", person=actor))
            row = (await conn.execute(sa.insert(NOTIFIED_DEVICE_OPERATION).values(
                actor=actor, id=operation_id, kind=kind, digest=digest, device=changed or device,
                outcome="rejected" if changed is None else "complete",
                reason="no_such_device" if changed is None else None,
            ).returning(NOTIFIED_DEVICE_OPERATION))).one()
        return _operation(row)

    async def add(
        self, *, actor: str, operation_id: UUID, digest: str, session_id: str, address: str,
        label: str, public_key: str,
    ) -> DeviceOperation:
        async def _apply(conn: AsyncConnection) -> UUID:
            mine = (await conn.execute(
                sa.select(_D.id).where(_D.person_id == actor, sa.or_(
                    _D.session_id == session_id, _D.address == address))
                .order_by((_D.session_id == session_id).desc()).limit(1)
                .with_for_update())).scalar_one_or_none()
            device = mine or uuid4()
            # The browser is this session's now, whoever had it added before.
            taken_from = await conn.scalars(sa.delete(NOTIFIED_DEVICE).where(
                _D.id != device, sa.or_(_D.session_id == session_id, _D.address == address),
            ).returning(_D.person_id))
            for person in {*taken_from} - {actor}:
                await publish(conn, management_notice("notified-devices", person=person))
            values = {"session_id": session_id, "label": label, "address": address,
                      "public_key": public_key}
            await conn.execute(
                sa.insert(NOTIFIED_DEVICE).values(id=device, person_id=actor, **values)
                if mine is None else
                sa.update(NOTIFIED_DEVICE).where(_D.id == device).values(**values))
            return device

        return await self._once(actor, operation_id, ADD_DEVICE, digest, _apply,
                                names=(session_id, address))

    async def renew(
        self, *, actor: str, operation_id: UUID, digest: str, session_id: str, device: UUID,
        address: str, public_key: str,
    ) -> DeviceOperation:
        async def _apply(conn: AsyncConnection) -> UUID | None:
            other = NOTIFIED_DEVICE.alias()
            return (await conn.execute(
                sa.update(NOTIFIED_DEVICE).values(address=address, public_key=public_key).where(
                    _D.id == device, _D.person_id == actor, _D.session_id == session_id,
                    ~sa.exists().where(other.c.address == address, other.c.id != device))
                .returning(_D.id))).scalar_one_or_none()

        return await self._once(actor, operation_id, RENEW_DEVICE, digest, _apply, device=device,
                                names=(session_id, address))

    async def remove(
        self, *, actor: str, operation_id: UUID, digest: str, device: UUID,
    ) -> DeviceOperation:
        async def _apply(conn: AsyncConnection) -> UUID | None:
            return (await conn.execute(
                sa.delete(NOTIFIED_DEVICE).where(_D.id == device, _D.person_id == actor)
                .returning(_D.id))).scalar_one_or_none()

        return await self._once(actor, operation_id, REMOVE_DEVICE, digest, _apply, device=device)

    async def owed(
        self, *, public_key: str, limit: int, except_for: frozenset[str] = frozenset(),
    ) -> tuple[OwedNotice, ...]:
        query = (
            sa.select(_D.id, _D.person_id, _D.session_id, _D.address, _D.owed_line, _D.tries,
                      _looking().label("looking"))
            .where(_D.due_at <= _NOW, _D.owed_at > _in(-LATE_SECONDS),
                   _D.public_key == public_key, _D.person_id.not_in(except_for))
            .order_by(_D.due_at).limit(limit))
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        return tuple(OwedNotice(device=r.id, person_id=r.person_id, session_id=r.session_id,
                                address=r.address, line=r.owed_line, tries=r.tries,
                                looking=r.looking) for r in rows)

    async def _change(
        self, owed: OwedNotice, after: int, *where: sa.ColumnElement[bool], **values: Any,
    ) -> bool:
        """Change the row only while it still owes this line `after` so many tries."""
        async with self._engine.begin() as conn:
            done = await conn.execute(sa.update(NOTIFIED_DEVICE).values(**values).where(
                _D.id == owed.device, _D.owed_line == owed.line, _D.tries == after,
                *where).returning(_D.id))
            return done.first() is not None

    async def settle(self, owed: OwedNotice) -> None:
        await self._change(owed, owed.tries, owed_line=None, owed_at=None, tries=0, due_at=None)

    async def claim(self, owed: OwedNotice) -> bool:
        return await self._change(owed, owed.tries, _D.due_at <= _NOW, sa.not_(_looking()),
                                  tries=owed.tries + 1, due_at=None)

    async def told(self, owed: OwedNotice) -> None:
        await self._change(owed, owed.tries + 1, owed_line=None, owed_at=None, tries=0, due_at=None)

    async def owe_again(self, owed: OwedNotice, *, seconds: float) -> None:
        await self._change(owed, owed.tries + 1, due_at=_in(seconds))

    async def _forget(self, *where: sa.ColumnElement[bool]) -> None:
        """Forget the devices and tell each of their people."""
        async with self._engine.begin() as conn:
            gone = await conn.scalars(
                sa.delete(NOTIFIED_DEVICE).where(*where).returning(_D.person_id))
            for person in {*gone}:
                await publish(conn, management_notice("notified-devices", person=person))

    async def forget(self, owed: OwedNotice) -> None:
        await self._forget(_D.id == owed.device, _D.address == owed.address)

    async def forget_sessions(self, person_id: str, session_id: str | None = None) -> None:
        one = () if session_id is None else (_D.session_id == session_id,)
        await self._forget(_D.person_id == person_id, *one)

    async def forget_other_keys(self, public_key: str) -> None:
        await self._forget(_D.public_key != public_key)

    async def sessions(self) -> dict[str, frozenset[str]]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(_D.person_id, _D.session_id))).all()
        found: dict[str, set[str]] = {}
        for row in rows:
            found.setdefault(row.person_id, set()).add(row.session_id)
        return {person: frozenset(sessions) for person, sessions in found.items()}


class SqlOpenPortals:
    """`OpenPortals`: one row for each live connection, which lapses by itself."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def opened(self, connection: UUID, person_id: str, *, seconds: float) -> None:
        async with self._engine.begin() as conn:
            held = (await conn.execute(sa.update(PORTAL_OPEN).values(until=_in(seconds))
                                       .where(_P.id == connection).returning(_P.id))).first()
            if held is None:
                # What a door that died left behind goes when its person comes back.
                await conn.execute(sa.delete(PORTAL_OPEN).where(
                    _P.person_id == person_id, _P.until <= _NOW))
                await conn.execute(sa.insert(PORTAL_OPEN).values(
                    id=connection, person_id=person_id, until=_in(seconds)))

    async def closed(self, connection: UUID) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(sa.delete(PORTAL_OPEN).where(_P.id == connection))
