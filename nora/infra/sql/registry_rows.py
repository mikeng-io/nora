"""PostgreSQL `RegistryRecord`: the resource registry read whole and changed by what differs."""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from typing import Any, Literal, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.access_contract import ResourceAddress, Statement
from nora.domain.changes import management_notice
from nora.domain.managed import OperationRecord
from nora.domain.registry_rows import (
    AddressRow,
    NamedResource,
    PermitRow,
    RegistryRefusedError,
    RegistryRows,
    RoomRow,
    SpaceRow,
    UnitRow,
    Waiting,
    keyed,
)
from nora.domain.resource_registry import ChannelObservation
from nora.infra.sql.changes import publish
from nora.infra.sql.engine import reading
from nora.infra.sql.managed_identity import MANAGED_MUTATION_LOCK
from nora.infra.sql.schema import REMINDERS
from nora.infra.sql.schema_managed import (
    ACCESS_STATEMENT,
    MANAGED_AUTHORITY_BLOCK,
    MANAGED_MEMBERSHIP,
    MANAGED_OPERATION,
    MANAGED_SCOPED_NAME,
    RESOURCE_CHANNEL_LISTING,
    RESOURCE_CHANNEL_OBSERVATION,
)
from nora.infra.sql.schema_registry import (
    PLATFORM_ADDRESS,
    RESOURCE,
    ROOM,
    SPACE,
    TOOL_PERMIT,
    UNIT,
)
from nora.infra.sql.statement_record import write_statements

#: Parents first, so what a row points at is there before it.
_TABLES = (RESOURCE, UNIT, SPACE, ROOM, PLATFORM_ADDRESS, TOOL_PERMIT)
#: What a change may take away; everything else is retired.
_REMOVED = (PLATFORM_ADDRESS, TOOL_PERMIT)
#: Of what a unique index allows one: the column, what it holds then (None: anything), what it holds
#: once given up, and the columns that say among which rows.
_ONLY_ONE: dict[str, tuple[tuple[str, object, object, tuple[str, ...]], ...]] = {
    "unit": (("is_primary", True, False, ()),),
    "room": (("is_home", True, False, ("unit_key",)), ("is_voice", True, False, ("space_key",)),
             ("label", None, None, ("unit_key",))),
    "platform_address": (("is_main", True, False, ("room_key",)),
                         ("use", "music", "excluded", ("space_key",))),
}
#: The kinds that statements, memberships and nicknames still call otherwise.
_KINDS = {"workspace": "instance", "group_room": "room"}


class SqlRegistryRecord:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine, self._reads = engine, reading(engine)

    async def read(self) -> RegistryRows:
        """What stands, all of one moment."""
        async with self._snapshot() as conn:
            return await _rows(conn)

    async def registry_revision(self) -> str | None:
        """The change that the registry is as it is by. Every one marks the instance with it."""
        async with self._reads.connect() as conn:
            return await conn.scalar(
                sa.select(RESOURCE.c.operation_id).where(RESOURCE.c.kind == "instance"))

    async def channels_seen(self) -> tuple[tuple[ChannelObservation, ...], frozenset[str]]:
        """The channels Nora last saw of each server, and the servers she ever listed whole."""
        async with self._snapshot() as conn:
            rows = (await conn.execute(sa.select(RESOURCE_CHANNEL_OBSERVATION))).mappings().all()
            listed = await conn.scalars(sa.select(RESOURCE_CHANNEL_LISTING.c.guild_id))
            return tuple(ChannelObservation(**row) for row in rows), frozenset(listed)

    @asynccontextmanager
    async def _snapshot(self) -> AsyncIterator[AsyncConnection]:
        engine = self._engine.execution_options(isolation_level="REPEATABLE READ")
        async with engine.connect() as conn:
            yield conn

    @asynccontextmanager
    async def changing(self, *, keep: bool = True) -> AsyncIterator[SqlRegistryTransaction]:
        """One change at a time, and none meanwhile of what else is written under this lock."""
        # Operations on people and access hold it (`BindingStore.mutation`) on a connection apart,
        # so their stores cannot take it too: they would wait for their caller. A store called
        # without it can still name what a change takes away, until foreign keys refuse that.
        try:
            async with self._engine.connect() as conn, conn.begin() as change:
                await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
                    sa.func.hashtextextended(MANAGED_MUTATION_LOCK, 0))))
                yield SqlRegistryTransaction(conn, await _rows(conn), await _named(conn))
                if not keep:
                    await change.rollback()
        except IntegrityError as exc:
            rule = getattr(getattr(exc.orig, "__cause__", None), "constraint_name", None)
            raise RegistryRefusedError(
                f"the database refuses it by its rule {rule or 'unknown'}") from None


class SqlRegistryTransaction:
    def __init__(
        self, conn: AsyncConnection, standing: RegistryRows, named: Collection[NamedResource],
    ) -> None:
        self._conn, self.standing, self.named = conn, standing, named

    async def write_registry(self, wanted: RegistryRows, operation: OperationRecord) -> None:
        """Write what differs, and mark each resource it touches as changed by `operation`."""
        before, after = keyed(self.standing), keyed(wanted)
        await self._conn.execute(sa.insert(MANAGED_OPERATION).values(
            operation_id=operation.operation_id, kind=operation.kind, state=operation.state.value,
            steps=dict(operation.steps), snapshot=dict(operation.snapshot),
            outcome=operation.outcome, detail=operation.detail, actor=operation.actor))
        for table in _TABLES:
            old, new = before[table.name], after[table.name]
            for key in old.keys() & new.keys():
                if given := _given_up(table.name, old[key], new[key]):
                    await self._conn.execute(sa.update(table).where(*_is(table, key)).values(given))
        # The instance is marked by every change, so that its mark is the registry's revision.
        touched = {("instance", wanted.instance)} if wanted.instance is not None else set()
        for table in _TABLES:
            old, new = before[table.name], after[table.name]
            changed = [key for key in old.keys() | new.keys() if old.get(key) != new.get(key)]
            for key in changed:
                touched |= {_owner(table.name, row)
                            for row in (old.get(key), new.get(key)) if row is not None}
            if (gone := old.keys() - new.keys()) and table not in _REMOVED:
                raise RegistryRefusedError(*(
                    f"{table.name} {' '.join(key)}: it is retired, never removed" for key in gone))
            for key in gone:
                await self._conn.execute(sa.delete(table).where(*_is(table, key)))
            marked = {"operation_id": operation.operation_id} if "operation_id" in table.c else {}
            for key in old.keys() & new.keys() & set(changed):
                await self._conn.execute(sa.update(table).where(*_is(table, key)).values(
                    **new[key], **marked))
            if added := [{**new[key], **marked} for key in sorted(new.keys() - old.keys())]:
                await self._conn.execute(sa.insert(table), added)
        await self._conn.execute(
            sa.update(RESOURCE).where(
                sa.tuple_(RESOURCE.c.kind, RESOURCE.c.key).in_(sorted(touched)),
                RESOURCE.c.operation_id != operation.operation_id,
            ).values(operation_id=operation.operation_id))

    async def write_statements(
        self, *, add: Collection[Statement] = (), release: Collection[Statement] = (),
        operation_id: str,
    ) -> None:
        """Change statements together with the rows they stand on."""
        await write_statements(self._conn, add=add, release=release, operation_id=operation_id)

    async def block_everyone(self, operation_id: str) -> None:
        """Leave every answer about access unavailable until a publish has the tree as it is now."""
        await self._conn.execute(
            pg_insert(MANAGED_AUTHORITY_BLOCK).values(subject_id=None, operation_id=operation_id)
            .on_conflict_do_nothing(constraint="uq_managed_authority_block_subject"))

    async def announce(self, places: Collection[ResourceAddress]) -> None:
        """Tell whoever manages each of these places that it changed."""
        for place in places:
            await publish(self._conn, management_notice("resources", resource=place))

    async def reminders_in(self, rooms: Collection[tuple[str, str]]) -> int:
        """How many reminders are still to be given in these rooms, by platform and id."""
        if not rooms:
            return 0
        return await self._conn.scalar(sa.select(sa.func.count()).select_from(REMINDERS).where(
            REMINDERS.c.state == "pending",
            sa.tuple_(REMINDERS.c.platform, REMINDERS.c.conversation_id).in_(sorted(rooms)))) or 0


def _is(table: sa.Table, key: tuple[str, ...]) -> list[sa.ColumnElement[bool]]:
    return [column == value for column, value in zip(table.primary_key, key, strict=True)]


def _given_up(table: str, old: dict[str, object], new: dict[str, object]) -> dict[str, object]:
    # Also what it takes along to where another may have it. All of it is laid down before anything
    # is written, so no order of the writes can refuse a move.
    return {column: empty for column, held, empty, scope in _ONLY_ONE.get(table, ())
            if old[column] is not None and held in (None, old[column])
            and any(old[name] != new[name] for name in (column, *scope))}


def _owner(table: str, row: dict[str, object]) -> tuple[str, str]:
    """The resource whose change a changed row is."""
    if table == "platform_address":
        kind = "room" if row["room_key"] is not None else "space"
        return kind, str(row[f"{kind}_key"])
    if table == "tool_permit":
        return str(row["resource_kind"]), str(row["resource_key"])
    return str(row["kind"] if table == "resource" else table), str(row["key"])


async def _rows(conn: AsyncConnection) -> RegistryRows:
    resources = (await conn.execute(sa.select(RESOURCE))).all()
    states = {(row.kind, row.key): {"state": row.state} | (
        {"waiting": Waiting(row.waiting_since, row.waiting_for)} if row.state == "waiting" else {})
        for row in resources}

    def of(found: sa.CursorResult[Any], *without: str) -> list[dict[str, Any]]:
        return [{name: value for name, value in row.items() if name not in without}
                | (states[row["kind"], row["key"]] if "kind" in row else {})
                for row in found.mappings()]

    units = of(await conn.execute(sa.select(UNIT)), "kind")
    spaces = of(await conn.execute(sa.select(SPACE)), "kind", "name", "listed_at")
    rooms = of(await conn.execute(sa.select(ROOM)), "kind")
    addresses = of(await conn.execute(sa.select(PLATFORM_ADDRESS)))
    permits = of(await conn.execute(sa.select(TOOL_PERMIT)), "operation_id")
    return RegistryRows(
        instance=next((key for kind, key in states if kind == "instance"), None),
        units=frozenset(UnitRow(**row) for row in units),
        spaces=frozenset(SpaceRow(**row) for row in spaces),
        rooms=frozenset(RoomRow(**row) for row in rooms),
        addresses=frozenset(AddressRow(**row) for row in addresses),
        permits=frozenset(PermitRow(**row) for row in permits),
    )


async def _named(conn: AsyncConnection) -> tuple[NamedResource, ...]:
    """What the three tables name that will point at `resource` by a foreign key."""
    sources: tuple[
        tuple[Literal["statement", "membership", "nickname"], sa.Column[str], sa.Column[str]], ...
    ] = (
        ("statement", ACCESS_STATEMENT.c.resource_kind, ACCESS_STATEMENT.c.resource_key),
        ("membership", MANAGED_MEMBERSHIP.c.scope_kind, MANAGED_MEMBERSHIP.c.scope_id),
        ("nickname", MANAGED_SCOPED_NAME.c.scope_kind, MANAGED_SCOPED_NAME.c.scope_id),
    )
    found = []
    for source, kind, key in sources:
        for row in await conn.execute(sa.select(kind, key).distinct()):
            called = cast(Literal["instance", "unit", "space", "room"], _KINDS.get(row[0], row[0]))
            found.append(NamedResource(source, called, row[1], raw=source != "statement"))
    return tuple(found)
