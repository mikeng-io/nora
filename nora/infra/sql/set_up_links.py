"""PostgreSQL `SetUpLinks`: one row of the operation journal for the link, and one for each
ceremony begun with it. Neither holds the secret or a ceremony, only their digests."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.access_contract import Action, Effect, Statement
from nora.domain.managed import (
    ManagedPerson,
    OperationJournalState,
    OperationRecord,
    PersonLifecycle,
)
from nora.domain.set_up import HANDLE, LASTS, TRIES, Ended, FirstPerson
from nora.infra.sql.managed_identity import MANAGED_MUTATION_LOCK
from nora.infra.sql.managed_operations import record_once
from nora.infra.sql.managed_registration import _insert_person
from nora.infra.sql.schema import ROW_HISTORY
from nora.infra.sql.schema_managed import ACCESS_STATEMENT, MANAGED_OPERATION
from nora.infra.sql.statement_record import statement_values

_LINK, _BEGUN = "set-up-link", "set-up-ceremony"
_O = MANAGED_OPERATION.c


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


async def _looked_after(conn: AsyncConnection) -> bool:
    """Whether her record holds, or ever held, that somebody may delegate on anything of hers."""
    image = ROW_HISTORY.c.image
    held, allow = Action.DELEGATE.value, Effect.ALLOW.value
    return bool(await conn.scalar(sa.select(sa.or_(
        sa.exists().where(ACCESS_STATEMENT.c.action == held, ACCESS_STATEMENT.c.effect == allow),
        sa.exists().where(
            ROW_HISTORY.c.table_name == ACCESS_STATEMENT.name,
            image["action"].astext == held, image["effect"].astext == allow)))))


async def _put(conn: AsyncConnection, id_: str, kind: str, snapshot: Mapping[str, Any]) -> None:
    row = {"kind": kind, "state": OperationJournalState.COMPLETE.value, "snapshot": dict(snapshot)}
    await conn.execute(pg_insert(MANAGED_OPERATION).values(operation_id=id_, **row)
                       .on_conflict_do_update(index_elements=["operation_id"], set_={
                           **row, "updated_at": sa.func.now()}))


async def _the_link(conn: AsyncConnection, secret: str) -> dict[str, Any] | None:
    """The link this secret is of, over or not, locked. A wrong one that names it takes a try."""
    found = await conn.scalar(sa.select(_O.snapshot).where(
        _O.operation_id == _LINK, _O.snapshot["handle"].astext == secret[:HANDLE],
    ).with_for_update())
    if found is None:
        return None
    link: dict[str, Any] = dict(found)
    if hmac.compare_digest(link["digest"], _digest(secret)):
        return link
    await _put(conn, _LINK, _LINK, {**link, "tries": link["tries"] + 1})
    return None


async def _now(conn: AsyncConnection) -> datetime:
    now: datetime = (await conn.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()
    return now


async def _open(conn: AsyncConnection, link: Mapping[str, Any]) -> bool:
    return (link["used_by"] is None and link["tries"] < TRIES
            and await _now(conn) < datetime.fromisoformat(link["until"])
            and not await _looked_after(conn))


async def _begun(conn: AsyncConnection, secret: str, ceremony: str) -> FirstPerson | None:
    found = await conn.scalar(sa.select(_O.snapshot).where(
        _O.operation_id == f"{_BEGUN}:{_digest(secret, ceremony)}", _O.kind == _BEGUN))
    return None if found is None else FirstPerson(**found)


async def _to_finish(
    conn: AsyncConnection, secret: str, ceremony: str,
) -> tuple[dict[str, Any], FirstPerson] | Ended:
    """The link and whom the ceremony was opened for, while they may still look after her."""
    link, first = await _the_link(conn, secret), await _begun(conn, secret, ceremony)
    if link is None or first is None or link["used_by"] == first.person_id:
        return Ended.CLOSED
    if link["used_by"] is not None or await _looked_after(conn):
        return Ended.ANOTHER_WAS_FIRST
    # The tries end what is begun, never what was begun while there were some.
    return (link, first) if await _open(conn, {**link, "tries": 0}) else Ended.CLOSED


class SqlSetUpLinks:
    """See `nora.domain.set_up.SetUpLinks`. The database's clock is the only one asked."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def make(self, secret: str) -> datetime | None:
        async with self._engine.begin() as conn:
            await _writer(conn)
            if await _looked_after(conn):
                return None
            until = await _now(conn) + LASTS
            await _put(conn, _LINK, _LINK, {
                "handle": secret[:HANDLE], "digest": _digest(secret), "tries": 0,
                "until": until.isoformat(), "used_by": None})
        return until

    async def opens(self, secret: str) -> bool:
        async with self._engine.begin() as conn:
            link = await _the_link(conn, secret)
            return link is not None and await _open(conn, link)

    async def begin(self, secret: str, ceremony: str, first: FirstPerson) -> bool:
        async with self._engine.begin() as conn:
            link = await _the_link(conn, secret)
            if link is None or not await _open(conn, link):
                return False
            await _put(conn, _LINK, _LINK, {**link, "tries": link["tries"] + 1})
            await _put(conn, f"{_BEGUN}:{_digest(secret, ceremony)}", _BEGUN, {
                "person_id": first.person_id, "name": first.name,
                "kratos_identity_id": first.kratos_identity_id})
        return True

    async def begun(self, secret: str, ceremony: str) -> FirstPerson | Ended:
        async with self._engine.begin() as conn:
            found = await _to_finish(conn, secret, ceremony)
        return found if isinstance(found, Ended) else found[1]

    async def look_after(
        self, secret: str, ceremony: str, *, statements: Iterable[Statement],
        operation: OperationRecord,
    ) -> Ended:
        async with self._engine.begin() as conn:
            await _writer(conn)
            found = await _to_finish(conn, secret, ceremony)
            if isinstance(found, Ended):
                return found
            link, first = found
            await _insert_person(conn, ManagedPerson(
                first.person_id, PersonLifecycle.ACTIVE, display_name=first.name,
                kratos_identity_id=first.kratos_identity_id))
            await conn.execute(sa.insert(ACCESS_STATEMENT), [
                {**statement_values(one), "operation_id": operation.operation_id}
                for one in statements])
            await record_once(conn, operation)
            await _put(conn, _LINK, _LINK, {**link, "used_by": first.person_id})
        return Ended.YOURS


async def _writer(conn: AsyncConnection) -> None:
    """Take the turn of whoever changes people and access, until this transaction ends."""
    await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
        sa.func.hashtextextended(MANAGED_MUTATION_LOCK, 0))))
