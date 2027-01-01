"""How each connection stands and what was asked of it (docs/design/system/connections.md).

`SqlConnections` is what the public door has: it reads how they stand and records what somebody
asks. `ConnectionDesk` is the main process's, which alone carries it out. What is asked is one row
of `managed_operation`; the row of an attempt also says how far it has come."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import MappingProxyType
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
from nora.domain.credentials import (
    CandidateWaitingError,
    CredentialActor,
    NoCredentialError,
    SecretValue,
)
from nora.domain.managed import OPERATOR_ACTOR
from nora.infra.sql.credentials import CredentialCustody, CredentialDoor
from nora.infra.sql.schema_credentials import (
    CONNECTION,
    CREDENTIAL,
    CREDENTIAL_EVENT,
    HOST_CONNECTION,
)
from nora.infra.sql.schema_managed import MANAGED_ALIAS, MANAGED_OPERATION

__all__ = [
    "Attempt", "ConnectionDesk", "ConnectionFacts", "Given", "InUse", "SqlConnections",
    "not_removed", "was_put_in_use",
]

_N, _C, _E, _H, _O = (CONNECTION.c, CREDENTIAL.c, CREDENTIAL_EVENT.c, HOST_CONNECTION.c,
                      MANAGED_OPERATION.c)
#: The revision of one that was never asked for.
NEVER = "none"
#: How long somebody has to say that an account is meant, and the longest anything may take.
LONGEST = sa.text("interval '10 minutes'")
_MAIN = CredentialActor(process="main")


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
    #: It is still open although nobody went on with it for too long.
    lapsed: bool = False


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

    @property
    def had_account(self) -> bool:
        """Whether an account is or was there, which only that one takes the place of."""
        return self.at_host or self.account_key is not None


#: Who asked, as the person they are now.
_BY = sa.func.coalesce(sa.select(MANAGED_ALIAS.c.person_id).where(
    MANAGED_ALIAS.c.former_person_id == _O.actor).scalar_subquery(), _O.actor)
_READ = (_O.operation_id, _O.kind, _BY.label("person_id"), _O.created_at, _O.snapshot, _O.state,
         _O.outcome, _O.detail, _O.steps, (_O.created_at < sa.func.now() - LONGEST).label("old"))


def _attempt(row: Any) -> Attempt:
    steps = row.steps or {}
    account = steps.get("account")
    return Attempt(
        row.operation_id, row.kind, str(row.snapshot.get("subject", "")), row.person_id,
        row.created_at, row.snapshot, "" if row.state == "pending" else row.outcome,
        cast("ConnectionRefusal | None", row.detail or None), steps.get("now", "asked"),
        None if account is None else OutsideAccount(account["key"], account["name"]),
        row.old and row.state == "pending")


def _open() -> sa.ColumnElement[bool]:
    return sa.and_(_O.state == "pending", _O.kind.in_(CONNECTION_KINDS))


class _Asked:
    """What was asked of a connection, by its id."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def attempt_of(self, id_: str) -> Attempt | None:
        """How it stands; None where nothing of that id was asked."""
        async with self._engine.connect() as conn:
            row = (await conn.execute(sa.select(*_READ).where(
                _O.operation_id == id_, _O.kind.in_(CONNECTION_KINDS)))).one_or_none()
        return None if row is None else _attempt(row)


class SqlConnections(_Asked):
    """For either door. Without `sealing` nothing can be given. A failed read or write
    raises."""

    def __init__(self, engine: AsyncEngine, *, sealing: CredentialDoor | None = None) -> None:
        super().__init__(engine)
        self._sealing = sealing

    @property
    def seals(self) -> bool:
        """Whether anything can be given through this door."""
        return self._sealing is not None

    async def connection_facts(self) -> dict[str, ConnectionFacts]:
        """By service; one that nothing was ever said of is not there."""
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(
                CONNECTION, _O.created_at.label("changed_at"),
            ).join(MANAGED_OPERATION, _O.operation_id == _N.operation_id))).all()
            hosts = (await conn.execute(sa.select(HOST_CONNECTION))).all()
            given = await _in_use(conn)
            open_ = {a.service: a for a in map(_attempt, await conn.execute(
                sa.select(*_READ).where(_open(), _O.kind == GIVE).order_by(_O.created_at.desc())))}
        found = {row.service: ConnectionFacts(
            row.account_key, row.account_name, row.wanted == "paused", row.operation_id,
            row.changed_at, given=given.get(row.service), attempt=open_.get(row.service),
        ) for row in rows}
        for host in hosts:
            kept = found.get(host.service, ConnectionFacts())
            key = kept.account_key or host.account_key
            found[host.service] = ConnectionFacts(
                key, host.account_name, revision=kept.revision, changed_at=host.linked_at,
                at_host=True,
            ) if host.here else replace(
                kept, account_key=key, account_name=kept.account_name or host.account_name)
        return found

    async def ask_connection(
        self, id_: str, kind: str, service: str, *, person_id: str, asked: Mapping[str, Any],
        value: tuple[str, SecretValue] | None = None,
    ) -> Attempt | None:
        """Record it once, with the sealed value it gives; None where the id is of something else.
        Asked again, it is told how it stands, and what was given then is not looked at."""
        snapshot = {**asked, "subject": service}
        async with self._engine.begin() as conn:
            new = (await conn.execute(sa.select(sa.func.nora_ask_connection(
                id_, kind, person_id, sa.cast(snapshot, _O.snapshot.type))))).scalar_one()
            if new and value is not None:
                if self._sealing is None:
                    raise RuntimeError("no credential can be given here")
                # While another waits, the main process finds none of this version and says so.
                with contextlib.suppress(CandidateWaitingError):
                    await self._sealing.give_credential(
                        service, value[0], value[1], operation_id=id_, within=conn,
                        by=CredentialActor(process=person_id) if person_id == OPERATOR_ACTOR
                        else CredentialActor(person_id=person_id))
            row = (await conn.execute(sa.select(*_READ).where(
                _O.operation_id == id_))).one()
        found = _attempt(row)
        same = (found.kind, found.service, found.person_id) == (kind, service, person_id)
        return found if same else None


def was_put_in_use(event: Any) -> sa.ColumnElement[bool]:
    """Of the columns of `credential_event`. The latest such event of a place names the version
    that is in use there, as long as it is `not_removed`."""
    return sa.and_(event.act == "replace", event.failure.is_(None))


def not_removed(used: Any, *before: sa.ColumnElement[int]) -> sa.ColumnElement[bool]:
    """Whether the version that `used` put in use is there still, or was at the event `before`."""
    gone = CREDENTIAL_EVENT.alias("gone")
    return ~sa.exists().where(_same_version(gone.c, used), gone.c.act == "remove",
                              gone.c.id > used.id, *(gone.c.id < id_ for id_ in before))


def _same_version(event: Any, used: Any) -> sa.ColumnElement[bool]:
    return sa.and_(event.service == used.service, event.name == used.name,
                   event.version == used.version, event.failure.is_(None))


async def _in_use(conn: AsyncConnection) -> dict[str, Given]:
    """The credentials in use, told from the record alone: the door cannot read `credential`."""
    used = sa.select(_E.id, _E.service, _E.name, _E.version, _E.recorded_at).where(
        was_put_in_use(_E)).ext(distinct_on(_E.service, _E.name)).order_by(
        _E.service, _E.name, _E.id.desc()).subquery("used")
    gave = CREDENTIAL_EVENT.alias("gave")
    rows = await conn.execute(
        sa.select(used.c.service, used.c.recorded_at, gave.c.person_id)
        .outerjoin(gave, sa.and_(_same_version(gave.c, used.c), gave.c.act == "give"))
        .where(not_removed(used.c)))
    return {service: Given(since, person) for service, since, person in rows}


@dataclass(frozen=True)
class InUse:
    """The version of a credential that is in use. A paused one is handed to nobody."""

    name: str
    version: str
    paused: bool


class ConnectionDesk(_Asked):
    """For the main process. Without `custody` it only says what stands at the host."""

    def __init__(self, engine: AsyncEngine, custody: CredentialCustody | None = None) -> None:
        super().__init__(engine)
        self._custody = custody

    async def say_at_host(
        self, kept: Mapping[str, str | None],
        linked: Mapping[str, OutsideAccount] = MappingProxyType({}),
    ) -> None:
        """Which services the host's files hold a credential for, with the account's name. Of those
        `linked` by a phone the account stays known once it is not there any more."""
        async with self._engine.begin() as conn:
            gone = _H.service.not_in(list(kept))
            await conn.execute(sa.delete(HOST_CONNECTION).where(gone, _H.account_key.is_(None)))
            await conn.execute(sa.update(HOST_CONNECTION).where(gone, _H.here).values(here=False))
            for service, name in kept.items():
                if service in linked:
                    await _say_linked(conn, service, linked[service])
                    continue
                # While it is signed out nobody says which it is, and then it is the one it was.
                add = pg_insert(HOST_CONNECTION).values(service=service, account_name=name)
                known = _H.account_key.is_not(None)
                now = sa.case((known, _H.account_name), else_=name)
                await conn.execute(add.on_conflict_do_update(
                    index_elements=[_H.service], set_={"here": True, "account_name": now},
                    where=sa.or_(~_H.here, _H.account_name.is_distinct_from(now))))

    async def say_linked(self, service: str, account: OutsideAccount) -> None:
        """Which account a phone has linked, as the platform says."""
        async with self._engine.begin() as conn:
            await _say_linked(conn, service, account)

    async def has_account(self, service: str) -> bool:
        """Whether one is or was there, so that none is linked as the first."""
        async with self._engine.connect() as conn:
            return bool(await conn.scalar(sa.select(sa.or_(
                sa.exists().where(_H.service == service),
                sa.exists().where(_N.service == service, _N.account_key.is_not(None))))))

    async def open_attempts(self) -> list[Attempt]:
        """What was asked and not carried out, the oldest first."""
        async with self._engine.connect() as conn:
            return [_attempt(row) for row in await conn.execute(
                sa.select(*_READ).where(_open()).order_by(_O.created_at, _O.operation_id))]

    async def in_use(self) -> dict[str, InUse]:
        """By service, without opening any."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                sa.select(_C.service, _C.name, _C.operation_id, _N.wanted)
                .join(CONNECTION, _N.service == _C.service).where(_C.state == "active"))
            return {service: InUse(name, version, wanted == "paused")
                    for service, name, version, wanted in rows}

    async def stopped_here(self, service: str) -> bool:
        """Whether somebody paused or disconnected here what was once connected here."""
        async with self._engine.connect() as conn:
            found = await conn.scalar(sa.select(sa.true()).where(
                _N.service == service, _N.account_key.is_not(None),
                sa.or_(_N.wanted == "paused", ~_active(service).exists())))
        return bool(found)

    async def account_on_record(self, service: str) -> str | None:
        """Which account it was, also after it was disconnected."""
        async with self._engine.connect() as conn:
            found: str | None = await conn.scalar(
                sa.select(_N.account_key).where(_N.service == service))
        return found

    async def come_to(
        self, attempt: Attempt, state: TryState, account: OutsideAccount | None = None,
    ) -> None:
        """Say how far an attempt is, and once the service said so, whose account it is."""
        steps: dict[str, Any] = {"now": state}
        if account is not None:
            steps["account"] = {"key": account.key, "name": account.name}
        async with self._engine.begin() as conn:
            await conn.execute(sa.update(MANAGED_OPERATION).where(
                _O.operation_id == attempt.id, _O.state == "pending",
            ).values(steps=steps, updated_at=sa.func.now()))

    async def refuse_attempt(self, attempt: Attempt, reason: ConnectionRefusal) -> None:
        """End it without an effect, and with it the candidate it gave."""
        async with self._engine.begin() as conn:
            await self._drop(conn, attempt, reason)

    async def put_in_use(
        self, attempt: Attempt, name: str, account: OutsideAccount | None, *,
        accepted: Attempt | None = None,
    ) -> ConnectionRefusal | None:
        """The candidate that worked takes the place of the one before, or the reason why not.
        An `account` has to be the one that was there, or `accepted` says that a first one is
        meant."""
        async with self._engine.begin() as conn:
            row = await _locked(conn, attempt.service)
            if not await _still_open(conn, attempt):
                return "no_such_attempt"
            # The first attempt made the row itself.
            if row is None or row.operation_id not in (attempt.asked.get("revision"), attempt.id):
                return "stale_revision"
            if account is not None and row.account_key is None and accepted is None:
                return "not_allowed"
            if account is not None and row.account_key not in (None, account.key):
                return "other_account"
            custody = self._keys()
            try:
                await custody.replace_credential(
                    attempt.service, name, version=attempt.id, by=_MAIN, within=conn)
            except NoCredentialError:
                return "failed"
            known = {} if account is None else {
                "account_key": account.key, "account_name": account.name}
            await conn.execute(sa.update(CONNECTION).where(
                _N.service == attempt.service).values(operation_id=attempt.id, **known))
            for ended in filter(None, (attempt, accepted)):
                await _end(conn, ended, "complete")
        return None

    async def leave_attempt(self, asked: Attempt, target: Attempt) -> None:
        """End `target` for whoever asked that, and remove what was given for it."""
        async with self._engine.begin() as conn:
            await self._drop(conn, target, "left")
            await _end(conn, asked, "complete")

    async def set_paused(self, asked: Attempt, *, paused: bool) -> ConnectionRefusal | None:
        """It keeps its account and its credential, which is handed to nobody while paused."""
        async with self._engine.begin() as conn:
            row = await _locked(conn, asked.service)
            if refused := await _cannot_change(conn, asked, row):
                return refused
            await conn.execute(sa.update(CONNECTION).where(_N.service == asked.service).values(
                wanted="paused" if paused else "on", operation_id=asked.id))
            await _end(conn, asked, "complete")
        return None

    async def end_connection(self, asked: Attempt, name: str) -> ConnectionRefusal | None:
        """Remove the credential, and one that is being tried. Which account it was stays known."""
        async with self._engine.begin() as conn:
            row = await _locked(conn, asked.service)
            if refused := await _cannot_change(conn, asked, row):
                return refused
            for trying in map(_attempt, (await conn.execute(sa.select(*_READ).where(
                    _open(), _O.kind == GIVE, _O.snapshot["subject"].astext == asked.service,
            ))).all()):
                await self._drop(conn, trying, "left")
            version = await conn.scalar(_active(asked.service, name))
            custody = self._keys()
            await custody.remove_credential(
                asked.service, name, version=str(version), by=_MAIN, within=conn)
            await conn.execute(sa.update(CONNECTION).where(_N.service == asked.service).values(
                wanted="on", operation_id=asked.id))
            await _end(conn, asked, "complete")
        return None

    def _keys(self) -> CredentialCustody:
        if self._custody is None:
            raise RuntimeError("no credential is kept here")
        return self._custody

    async def _drop(
        self, conn: AsyncConnection, attempt: Attempt, reason: ConnectionRefusal,
    ) -> None:
        if not await _still_open(conn, attempt):
            return
        # By its version alone: this process may not know the service. None is there where another
        # one waited.
        for service, name in (await conn.execute(sa.select(_C.service, _C.name).where(
                _C.operation_id == attempt.id, _C.state == "candidate"))).all():
            await self._keys().remove_credential(
                service, name, version=attempt.id, by=_MAIN,
                turned_away=reason == "turned_away", within=conn)
        await _end(conn, attempt, "rejected", reason)


async def _say_linked(conn: AsyncConnection, service: str, account: OutsideAccount) -> None:
    add = pg_insert(HOST_CONNECTION).values(
        service=service, account_key=account.key, account_name=account.name,
        linked_at=sa.func.now())
    other = _H.account_key.is_distinct_from(account.key)
    await conn.execute(add.on_conflict_do_update(
        index_elements=[_H.service], set_={
            "here": True, "account_key": account.key, "account_name": account.name,
            "linked_at": sa.case((other, sa.func.now()), else_=_H.linked_at)},
        where=sa.or_(other, ~_H.here, _H.account_name.is_distinct_from(account.name))))


def _active(service: str, name: str | None = None) -> sa.Select[Any]:
    query = sa.select(_C.operation_id).where(_C.service == service, _C.state == "active")
    return query if name is None else query.where(_C.name == name)


async def _locked(conn: AsyncConnection, service: str) -> Any:
    return (await conn.execute(sa.select(CONNECTION).where(
        _N.service == service).with_for_update())).one_or_none()


async def _still_open(conn: AsyncConnection, attempt: Attempt) -> bool:
    row = await conn.execute(sa.select(_O.operation_id).where(
        _O.operation_id == attempt.id, _O.state == "pending").with_for_update())
    return row.first() is not None


async def _cannot_change(
    conn: AsyncConnection, asked: Attempt, row: Any,
) -> ConnectionRefusal | None:
    if row is None or (await conn.execute(_active(asked.service))).first() is None:
        return "not_connected"
    return None if row.operation_id == asked.asked.get("revision") else "stale_revision"


async def _end(
    conn: AsyncConnection, attempt: Attempt, outcome: str, reason: ConnectionRefusal | None = None,
) -> None:
    await conn.execute(sa.update(MANAGED_OPERATION).where(
        _O.operation_id == attempt.id, _O.state == "pending",
    ).values(state="complete", outcome=outcome, detail=reason or "", updated_at=sa.func.now()))
