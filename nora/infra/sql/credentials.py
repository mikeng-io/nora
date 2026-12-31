"""The custody of outside credentials: sealed in the database, opened by the main process alone.

`CredentialDoor` is all the public door has: it adds a sealed candidate and reads none. The
main process adds one with it too, for the operator at the private door.
`CredentialCustody` opens, replaces, removes and locks anew. Each writes what it did in
`credential_event`, in the same transaction, so nothing is opened without its record."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.credentials import (
    AlreadyGivenError,
    CandidateWaitingError,
    CredentialAct,
    CredentialActor,
    CredentialFailure,
    CredentialPlace,
    CredentialState,
    LockedKey,
    LockingKey,
    MasterKey,
    MasterKeyError,
    NoCredentialError,
    SealBrokenError,
    SealedCredential,
    SecretValue,
)
from nora.infra.credentials import open_sealed, relock, seal
from nora.infra.sql.schema_credentials import CONNECTION, CREDENTIAL, CREDENTIAL_EVENT

__all__ = ["CredentialCustody", "CredentialDoor", "OpenedCredential"]

_C, _E = CREDENTIAL.c, CREDENTIAL_EVENT.c
_CANDIDATE: CredentialState = "candidate"
_ACTIVE: CredentialState = "active"
_NONE = "there is no such credential"


def _taken(exc: IntegrityError) -> CredentialFailure | None:
    """Which rule of `credential` kept a candidate out, by the constraint's name."""
    name = getattr(getattr(exc.orig, "__cause__", None), "constraint_name", None)
    if name == "credential_version_key":
        return "already_given"
    return "waiting" if name == "credential_pkey" else None


async def _record(
    conn: AsyncConnection, act: CredentialAct, place: CredentialPlace, by: CredentialActor,
    failure: CredentialFailure | None = None,
) -> None:
    await conn.execute(sa.insert(CREDENTIAL_EVENT).inline().values(
        service=place.service, name=place.name, version=place.version, act=act,
        person_id=by.person_id, process=by.process, failure=failure))


@asynccontextmanager
async def _step(engine: AsyncEngine, within: AsyncConnection | None) -> AsyncIterator[
        AsyncConnection]:
    """The caller's own transaction, or one for this step alone."""
    if within is not None:
        yield within
        return
    async with engine.begin() as conn:
        yield conn


def _failure(refused: MasterKeyError | SealBrokenError) -> CredentialFailure:
    return "master_key" if isinstance(refused, MasterKeyError) else "seal"


class CredentialDoor:
    """What may be done with the public half of the master key alone."""

    def __init__(self, engine: AsyncEngine, *, instance: str, key: LockingKey) -> None:
        self._engine, self._instance, self._key = engine, instance, key

    async def give_credential(
        self, service: str, name: str, value: SecretValue, *, operation_id: str,
        by: CredentialActor, within: AsyncConnection | None = None,
    ) -> None:
        """Seal `value` and leave it to be tried, beside the one in use. The operation is recorded
        before it, and is the value's version. Raises `CandidateWaitingError` while one waits, and
        `AlreadyGivenError` where that operation gave one before, whatever became of it."""
        place = CredentialPlace(self._instance, service, name, operation_id)
        sealed = seal(value, place, self._key)
        async with _step(self._engine, within) as conn:
            await conn.execute(pg_insert(CONNECTION).values(
                service=service, operation_id=operation_id,
            ).on_conflict_do_nothing(index_elements=[CONNECTION.c.service]))
            failure = await self._keep(conn, place, sealed)
            await _record(conn, "give", place, by, failure)
        if failure == "already_given":
            raise AlreadyGivenError(f"this {name} of {service} was given before")
        if failure is not None:
            raise CandidateWaitingError(f"another {name} of {service} is still being tried")

    async def _keep(
        self, conn: AsyncConnection, place: CredentialPlace, sealed: SealedCredential,
    ) -> CredentialFailure | None:
        # Only the record knows a version that is gone from `credential`.
        given = await conn.execute(sa.select(_E.id).where(
            _E.service == place.service, _E.name == place.name, _E.version == place.version,
            _E.act == "give", _E.failure.is_(None)).limit(1))
        if given.first() is not None:
            return "already_given"
        try:
            async with conn.begin_nested():
                await conn.execute(sa.insert(CREDENTIAL).inline().values(
                    service=place.service, name=place.name, sealed_value=sealed.sealed_value,
                    sealed_data_key=sealed.key.sealed_data_key,
                    master_key_id=sealed.key.master_key_id, operation_id=place.version))
        except IntegrityError as exc:
            failure = _taken(exc)
            if failure is None:
                raise
            return failure
        return None


@dataclass(frozen=True)
class OpenedCredential:
    version: str
    value: SecretValue


class CredentialCustody:
    """For the main process. `keys` are its master keys, the present one first."""

    def __init__(self, engine: AsyncEngine, *, instance: str, keys: Sequence[MasterKey]) -> None:
        if not keys:
            raise MasterKeyError("the custody of credentials needs a master key")
        self._engine, self._instance = engine, instance
        self._present = keys[0].public_half
        self._keys = {key.public_half.id: key for key in keys}

    def _key(self, master_key_id: str) -> MasterKey:
        key = self._keys.get(master_key_id)
        if key is None:
            raise MasterKeyError("the master key that locked this credential is not here")
        return key

    def _place(self, row: Any) -> CredentialPlace:
        return CredentialPlace(self._instance, row.service, row.name, row.operation_id)

    async def open_credential(
        self, service: str, name: str, *, by: CredentialActor, state: CredentialState = _ACTIVE,
    ) -> OpenedCredential:
        """The value, for the process `by`. One that does not open is recorded, then raised."""
        async with self._engine.begin() as conn:
            row = (await conn.execute(sa.select(CREDENTIAL).where(
                _C.service == service, _C.name == name, _C.state == state))).one_or_none()
            if row is None:
                raise NoCredentialError(_NONE)
            place = self._place(row)
            refused: MasterKeyError | SealBrokenError
            try:
                value = await open_sealed(SealedCredential(
                    row.sealed_value, LockedKey(row.master_key_id, row.sealed_data_key),
                ), place, self._key(row.master_key_id))
            except (MasterKeyError, SealBrokenError) as exc:
                refused = exc
                await _record(conn, "open", place, by, _failure(exc))
            else:
                await _record(conn, "open", place, by)
                return OpenedCredential(row.operation_id, value)
        raise refused

    async def replace_credential(
        self, service: str, name: str, *, version: str, by: CredentialActor,
        within: AsyncConnection | None = None,
    ) -> None:
        """The candidate that was tried takes the place of the one in use, which is deleted."""
        place = CredentialPlace(self._instance, service, name, version)
        async with _step(self._engine, within) as conn:
            # Both rows, in the order `relock_credentials` locks them.
            rows = (await conn.execute(sa.select(_C.state, _C.operation_id).where(
                _C.service == service, _C.name == name,
            ).order_by(_C.state).with_for_update())).all()
            if (_CANDIDATE, version) not in [tuple(row) for row in rows]:
                raise NoCredentialError(_NONE)
            await conn.execute(sa.delete(CREDENTIAL).where(
                _C.service == service, _C.name == name, _C.state == _ACTIVE))
            await conn.execute(sa.update(CREDENTIAL).where(
                _C.service == service, _C.name == name, _C.state == _CANDIDATE,
            ).values(state=_ACTIVE))
            await _record(conn, "replace", place, by)

    async def remove_credential(
        self, service: str, name: str, *, version: str, by: CredentialActor,
        turned_away: bool = False,
        within: AsyncConnection | None = None,
    ) -> None:
        """Delete that version, in use or not. `turned_away` says that the service refused it when
        it was tried, and then only a candidate is deleted."""
        place = CredentialPlace(self._instance, service, name, version)
        async with _step(self._engine, within) as conn:
            gone = await conn.execute(sa.delete(CREDENTIAL).where(
                _C.service == service, _C.name == name, _C.operation_id == version,
                _C.state == _CANDIDATE if turned_away else sa.true()))
            if not gone.rowcount:
                raise NoCredentialError(_NONE)
            await _record(conn, "refuse" if turned_away else "remove", place, by)

    async def relock_credentials(self, *, by: CredentialActor) -> int:
        """Lock under the present master key what an earlier one locked, all or nothing, and count
        it. The order of a change: this process holds both keys, the door has the new public half,
        then this, then the old key goes. Otherwise what was given in between never opens."""
        refused: MasterKeyError | SealBrokenError
        try:
            async with self._engine.begin() as conn:
                rows = (await conn.execute(
                    sa.select(_C.service, _C.name, _C.state, _C.operation_id, _C.master_key_id,
                              _C.sealed_data_key)
                    .where(_C.master_key_id != self._present.id)
                    .order_by(_C.service, _C.name, _C.state).with_for_update())).all()
                for row in rows:
                    place = self._place(row)
                    locked = await relock(
                        LockedKey(row.master_key_id, row.sealed_data_key), place,
                        old=self._key(row.master_key_id), new=self._present)
                    await conn.execute(sa.update(CREDENTIAL).where(
                        _C.service == row.service, _C.name == row.name, _C.state == row.state,
                    ).values(sealed_data_key=locked.sealed_data_key,
                             master_key_id=locked.master_key_id))
                    await _record(conn, "relock", place, by)
                return len(rows)
        except (MasterKeyError, SealBrokenError) as exc:
            refused = exc
        async with self._engine.begin() as conn:
            await _record(conn, "relock", place, by, _failure(refused))
        raise type(refused)(f"the {row.state} {row.name} of {row.service} cannot be locked "
                            f"anew, and nothing was changed: {refused}")
