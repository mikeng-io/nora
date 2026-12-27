"""How each connection stands and what was asked of it (docs/design/system/connections.md).

`SqlConnections` is what the public door has, and `ConnectionDesk` is the main process's. What is
asked is one row of `managed_operation`; the row of an attempt also says how far it has come."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.connections import (
    CONNECTION_KINDS,
    GIVE,
    ConnectionRefusal,
    OutsideAccount,
    TryState,
)
from nora.infra.sql.schema_credentials import (
    CONNECTION,
    CREDENTIAL,
    CREDENTIAL_EVENT,
    HOST_CONNECTION,
)
from nora.infra.sql.schema_managed import MANAGED_OPERATION

__all__ = ["Attempt", "ConnectionDesk", "ConnectionFacts", "Given", "SqlConnections"]

_N, _C, _E, _H, _O = (CONNECTION.c, CREDENTIAL.c, CREDENTIAL_EVENT.c, HOST_CONNECTION.c,
                      MANAGED_OPERATION.c)
#: The revision of one that was never asked for.
NEVER = "none"


@dataclass(frozen=True)
class Given:
    """That a credential is in use, since when and by whom."""

    since: datetime
    person_id: str | None


@dataclass(frozen=True)
class Attempt:
    """What was asked, and how it stands. `outcome` is empty while it is open."""

    id: str
    kind: str
    service: str
    person_id: str | None
    asked_at: datetime
    asked: Mapping[str, Any] = field(default_factory=dict)
    outcome: str = ""
    reason: ConnectionRefusal | None = None
    state: TryState = "asked"
    account: OutsideAccount | None = None


@dataclass(frozen=True)
class ConnectionFacts:
    """What the record says of one service, whatever its health."""

    account_key: str | None = None
    account_name: str | None = None
    paused: bool = False
    revision: str = NEVER
    changed_at: datetime | None = None
    at_host: bool = False
    given: Given | None = None
    attempt: Attempt | None = None


_READ = (_O.operation_id, _O.kind, _O.actor, _O.created_at, _O.snapshot, _O.state, _O.outcome,
         _O.detail, _O.steps)


def _attempt(row: Any) -> Attempt:
    steps = row.steps or {}
    account = steps.get("account")
    return Attempt(
        row.operation_id, row.kind, str(row.snapshot.get("subject", "")), row.actor,
        row.created_at, row.snapshot, "" if row.state == "pending" else row.outcome,
        cast("ConnectionRefusal | None", row.detail or None), steps.get("now", "asked"),
        None if account is None else OutsideAccount(account["key"], account["name"]))


def _open() -> sa.ColumnElement[bool]:
    return sa.and_(_O.state == "pending", _O.kind.in_(CONNECTION_KINDS))


class SqlConnections:
    """For the public door. A failed read raises."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def connection_facts(self) -> dict[str, ConnectionFacts]:
        """By service; one that nothing was ever said of is not there."""
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(
                CONNECTION, _O.created_at.label("changed_at"),
            ).join(MANAGED_OPERATION, _O.operation_id == _N.operation_id))).all()
            hosts = {row.service: row.account_name
                     for row in await conn.execute(sa.select(HOST_CONNECTION))}
            given = await _in_use(conn)
            open_ = {a.service: a for a in map(_attempt, await conn.execute(
                sa.select(*_READ).where(_open(), _O.kind == GIVE).order_by(_O.created_at.desc())))}
        found = {row.service: ConnectionFacts(
            row.account_key, row.account_name, row.wanted == "paused", row.operation_id,
            row.changed_at, given=given.get(row.service), attempt=open_.get(row.service),
        ) for row in rows}
        for service, name in hosts.items():
            kept = found.get(service, ConnectionFacts())
            found[service] = ConnectionFacts(
                kept.account_key, name, revision=kept.revision, at_host=True)
        return found


async def _in_use(conn: AsyncConnection) -> dict[str, Given]:
    """The credentials in use, told from the record alone: the door cannot read `credential`."""
    used = sa.select(_E.id, _E.service, _E.name, _E.version, _E.recorded_at).where(
        _E.act == "replace", _E.failure.is_(None)).ext(distinct_on(_E.service, _E.name)).order_by(
        _E.service, _E.name, _E.id.desc()).subquery("used")
    gone, gave = CREDENTIAL_EVENT.alias("gone"), CREDENTIAL_EVENT.alias("gave")
    same = [sa.and_(e.c.service == used.c.service, e.c.name == used.c.name,
                    e.c.version == used.c.version, e.c.failure.is_(None)) for e in (gone, gave)]
    rows = await conn.execute(
        sa.select(used.c.service, used.c.recorded_at, gave.c.person_id)
        .outerjoin(gave, sa.and_(same[1], gave.c.act == "give"))
        .where(~sa.exists().where(same[0], gone.c.act == "remove", gone.c.id > used.c.id)))
    return {service: Given(since, person) for service, since, person in rows}


class ConnectionDesk:
    """For the main process."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def say_at_host(self, kept: Mapping[str, str | None]) -> None:
        """Which services the host's files hold a credential for, with the account's name."""
        async with self._engine.begin() as conn:
            await conn.execute(sa.delete(HOST_CONNECTION).where(_H.service.not_in(list(kept))))
            for service, name in kept.items():
                add = pg_insert(HOST_CONNECTION).values(service=service, account_name=name)
                await conn.execute(add.on_conflict_do_update(
                    index_elements=[_H.service], set_={"account_name": name},
                    where=_H.account_name.is_distinct_from(name)))
