"""PostgreSQL `RegistryRecord`: the resource registry read whole and changed by what differs.

The tables name a place by its id. The rest of Nora names it by its key: a unit by its slug, a space
or a room by the id its platform gave it first. Only this module knows both."""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, Literal, cast
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.access_contract import ResourceAddress, Statement
from nora.domain.changes import management_notice
from nora.domain.managed import OperationRecord
from nora.domain.registry_rows import (
    AddressRow,
    Keyed,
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
from nora.domain.resource_registry import ChannelObservation, room_address, space_address
from nora.infra.sql.changes import publish
from nora.infra.sql.engine import reading
from nora.infra.sql.managed_identity import MANAGED_MUTATION_LOCK
from nora.infra.sql.schema import REMINDERS
from nora.infra.sql.schema_managed import (
    ACCESS_STATEMENT,
    MANAGED_AUTHORITY_BLOCK,
    MANAGED_MEMBERSHIP,
    MANAGED_OPERATION,
    MANAGED_PERSON,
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
#: What a table calls the key of a row of the registry, and of which kind of place that is.
_IDS = {"unit_key": ("unit_id", "unit"), "space_key": ("space_id", "space"),
        "room_key": ("room_id", "room")}
#: Each place's id by its kind and key.
_Ids = dict[tuple[str, str], UUID]
#: The kinds that statements, memberships and nicknames still call otherwise.
_KINDS = {"group_room": "room"}


class SqlRegistryRecord:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine, self._reads = engine, reading(engine)

    async def read(self) -> RegistryRows:
        """What stands, all of one moment."""
        async with self._snapshot() as conn:
            return (await _rows(conn))[0]

    async def registry_revision(self) -> str | None:
        """The change that the registry is as it is by. Every one marks the instance with it."""
        async with self._reads.connect() as conn:
            found = await conn.scalar(
                sa.select(RESOURCE.c.operation_id).where(RESOURCE.c.kind == "instance"))
            return None if found is None else str(found)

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
                standing, ids = await _rows(conn)
                changed_by = await conn.scalar(sa.select(MANAGED_OPERATION.c.kind).join(
                    RESOURCE, RESOURCE.c.operation_id == MANAGED_OPERATION.c.id).where(
                    RESOURCE.c.kind == "instance"))
                yield SqlRegistryTransaction(conn, standing, await _named(conn), ids, changed_by)
                if not keep:
                    await change.rollback()
        except IntegrityError as exc:
            rule = getattr(getattr(exc.orig, "__cause__", None), "constraint_name", None)
            raise RegistryRefusedError(
                f"the database refuses it by its rule {rule or 'unknown'}") from None


class SqlRegistryTransaction:
    def __init__(
        self, conn: AsyncConnection, standing: RegistryRows, named: Collection[NamedResource],
        ids: _Ids, changed_by: str | None,
    ) -> None:
        self._conn, self.standing, self.named, self._ids = conn, standing, named, dict(ids)
        self.changed_by = changed_by
        self._let_go: list[UUID] = []

    @property
    def lets_rooms_go(self) -> bool:
        return bool(self._let_go)

    def rename_room(self, old: str, new: str) -> None:
        self._ids["room", new] = self._ids.pop(("room", old))
        rows = self.standing
        self.standing = replace(
            rows,
            rooms=frozenset(replace(row, key=new) if row.key == old else row for row in rows.rooms),
            addresses=frozenset(replace(row, room_key=new) if row.room_key == old else row
                                for row in rows.addresses),
            permits=frozenset(
                replace(row, resource_key=new)
                if (row.resource_kind, row.resource_key) == ("room", old) else row
                for row in rows.permits))

    async def let_room_go(self, key: str) -> None:
        room, rows = self._ids.pop(("room", key)), self.standing
        self._let_go.append(room)
        await self._conn.execute(sa.update(RESOURCE).where(RESOURCE.c.id == room).values(
            state="removed", waiting_since=None, waiting_for_id=None))
        await self._conn.execute(sa.update(ROOM).where(ROOM.c.id == room).values(
            label=None, is_home=False, is_voice=False))
        await self._conn.execute(
            sa.delete(PLATFORM_ADDRESS).where(PLATFORM_ADDRESS.c.room_id == room))
        await self._conn.execute(sa.delete(TOOL_PERMIT).where(TOOL_PERMIT.c.resource_id == room))
        self.standing = replace(
            rows, rooms=frozenset(row for row in rows.rooms if row.key != key),
            addresses=frozenset(row for row in rows.addresses if row.room_key != key),
            permits=frozenset(row for row in rows.permits
                              if (row.resource_kind, row.resource_key) != ("room", key)))

    async def write_registry(self, wanted: RegistryRows, operation: OperationRecord) -> None:
        """Write what differs, and mark each resource it touches as changed by `operation`."""
        before, after = _stored(self.standing), _stored(wanted)
        operation_id = await self._conn.scalar(sa.insert(MANAGED_OPERATION).values(
            operation_id=operation.operation_id, kind=operation.kind, state=operation.state.value,
            steps=dict(operation.steps), snapshot=dict(operation.snapshot),
            outcome=operation.outcome, detail=operation.detail, actor=operation.actor,
        ).returning(MANAGED_OPERATION.c.id))
        for table in _TABLES:
            old, new = before[table.name], after[table.name]
            for key in old.keys() & new.keys():
                if given := _given_up(table.name, old[key], new[key]):
                    await self._conn.execute(
                        sa.update(table).where(*self._is(table, key)).values(given))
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
                    f"{table.name} {' '.join(map(str, key))}: it is retired, never removed"
                    for key in gone))
            for key in gone:
                await self._conn.execute(sa.delete(table).where(*self._is(table, key)))
            marked = {"operation_id": operation_id} if "operation_id" in table.c else {}
            for key in old.keys() & new.keys() & set(changed):
                await self._conn.execute(sa.update(table).where(*self._is(table, key)).values(
                    **self._values(table, new[key]), **marked))
            added = [new[key] for key in sorted(new.keys() - old.keys())]
            if table is RESOURCE:
                for row in added:
                    await self._add_place(row, marked)
            elif added:
                await self._conn.execute(
                    sa.insert(table), [{**self._values(table, row), **marked} for row in added])
        await self._conn.execute(
            sa.update(RESOURCE).where(
                RESOURCE.c.id.in_([*(self._ids[place] for place in touched), *self._let_go]),
                RESOURCE.c.operation_id != operation_id,
            ).values(operation_id=operation_id))

    async def _add_place(self, row: dict[str, object], marked: dict[str, UUID | None]) -> None:
        kind, key = str(row["kind"]), str(row["key"])
        made = await self._conn.execute(sa.insert(RESOURCE).values(
            **self._values(RESOURCE, row), **marked,
            slug=key if kind in ("instance", "unit") else None).returning(RESOURCE.c.id))
        self._ids[kind, key] = made.scalar_one()

    def _values(self, table: sa.Table, row: dict[str, object]) -> dict[str, Any]:
        """What the table holds of a row, each place by its id."""
        values: dict[str, Any] = {}
        for name, value in row.items():
            if name in _IDS:
                column, kind = _IDS[name]
                values[column] = None if value is None else self._ids[kind, str(value)]
            elif name == "resource_key":
                values["resource_id"] = self._ids[str(row["resource_kind"]), str(value)]
            elif name == "waiting_for":
                person = sa.select(MANAGED_PERSON.c.id).where(MANAGED_PERSON.c.person_id == value)
                values["waiting_for_id"] = None if value is None else person.scalar_subquery()
            elif name != "key":
                values[name] = value
            elif table is not RESOURCE:
                values["id"] = self._ids[table.name, str(value)]
        return values

    def _is(self, table: sa.Table, key: tuple[Any, ...]) -> list[sa.ColumnElement[bool]]:
        c = table.c
        if table is PLATFORM_ADDRESS:
            return [column == value for column, value in zip(
                (c.platform, c.of_space, c.native_id), key, strict=True)]
        if table is TOOL_PERMIT:
            kind, place, audience, server = key
            return [c.resource_id == self._ids[kind, place], c.audience == audience,
                    c.tool_server == server]
        return [c.id == self._ids[key if table is RESOURCE else (table.name, key[0])]]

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


def _stored(rows: RegistryRows) -> Keyed:
    """The rows as the tables divide them: a server's own id is one of the ids of its platform."""
    tables = keyed(rows)
    addresses: dict[tuple[Any, ...], dict[str, object]] = {
        (platform, False, native_id): row
        for (platform, native_id), row in tables["platform_address"].items()}
    for (key,), space in tables["space"].items():
        native_id = space.pop("native_id")
        addresses[space["platform"], True, native_id] = {
            "platform": space["platform"], "native_id": native_id, "use": "space",
            "space_key": key, "room_key": None, "is_main": False, "name": None, "category": None}
    return {**tables, "platform_address": addresses}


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


async def _rows(conn: AsyncConnection) -> tuple[RegistryRows, _Ids]:
    """What stands, and the id of each place in it."""
    resources = (await conn.execute(
        sa.select(RESOURCE, MANAGED_PERSON.c.person_id.label("waiting_for")).outerjoin(
            MANAGED_PERSON, MANAGED_PERSON.c.id == RESOURCE.c.waiting_for_id))).all()
    addresses = (await conn.execute(sa.select(PLATFORM_ADDRESS))).mappings().all()
    states = {row.id: {"state": row.state} | (
        {"waiting": Waiting(row.waiting_since, row.waiting_for)} if row.state == "waiting" else {})
        for row in resources}
    servers = {row["space_id"]: row["native_id"] for row in addresses if row["use"] == "space"}
    keys: dict[UUID | None, Any] = {None: None} | {
        row.id: row.slug for row in resources if row.kind in ("instance", "unit")}
    keys |= {row["space_id"]: space_address(row["platform"], row["native_id"]).key
             for row in addresses if row["use"] == "space"}
    keys |= {row["room_id"]: room_address(row["platform"], row["native_id"]).key
             for row in addresses if row["is_main"]}

    def of(row: sa.RowMapping, *without: str) -> dict[str, Any]:
        """A row as the registry has it: every place by its key."""
        held: dict[str, Any] = {}
        for name, value in row.items():
            if name in ("id", "kind", *without):
                continue
            place = name.endswith("_id") and name != "native_id"
            held[f"{name.removesuffix('_id')}_key" if place else name] = (
                keys[value] if place else value)
        return held if "kind" not in row else held | {"key": keys[row["id"]]} | states[row["id"]]

    units = (await conn.execute(sa.select(UNIT))).mappings()
    spaces = (await conn.execute(sa.select(SPACE))).mappings()
    # One that was let go has no id left, so no key names it.
    rooms = [row for row in (await conn.execute(sa.select(ROOM))).mappings()
             if row["id"] in keys or states[row["id"]]["state"] != "removed"]
    permits = (await conn.execute(sa.select(TOOL_PERMIT))).mappings()
    rows = RegistryRows(
        instance=next((row.slug for row in resources if row.kind == "instance"), None),
        units=frozenset(UnitRow(**of(row)) for row in units),
        spaces=frozenset(
            SpaceRow(**of(row, "name", "listed_at"), native_id=servers[row["id"]])
            for row in spaces),
        rooms=frozenset(RoomRow(**of(row)) for row in rooms),
        addresses=frozenset(
            AddressRow(**of(row, "of_space")) for row in addresses if row["use"] != "space"),
        permits=frozenset(
            PermitRow(**of(row, "operation_id")) for row in permits),
    )
    return rows, {(row.kind, keys[row.id]): row.id for row in resources if row.id in keys}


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
