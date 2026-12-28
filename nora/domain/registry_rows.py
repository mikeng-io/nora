"""The resource registry as it is stored (`docs/design/identity/resources.md`): one value for
everything the tables hold, so that a change is made and checked whole."""

from __future__ import annotations

from collections.abc import Collection
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Literal, Protocol

from nora.domain.access_contract import ResourceAddress, Statement
from nora.domain.managed import OperationRecord

#: `retired`: its server's listing shows the channel no more, and may again. `removed`: somebody
#: took it away, and only somebody brings it back.
State = Literal["active", "waiting", "retired", "removed"]
Use = Literal["room", "music", "excluded"]

NOTE_LENGTH = 200
#: What writes the rows as `policy.toml` has them: each start and reload, and the import, which
#: hands them over once.
FOLLOWED, IMPORTED = "registry_file", "registry_import"
FILE_KINDS = (FOLLOWED, IMPORTED)
CHAT_PLATFORMS = frozenset({"signal", "discord", "whatsapp", "instagram", "telegram"})


class RegistryRefusedError(Exception):
    """A change of the registry that is refused whole. Each reason names keys and ids alone."""

    def __init__(self, *reasons: str) -> None:
        super().__init__("\n".join(reasons))
        self.reasons = reasons


@dataclass(frozen=True)
class Waiting:
    """Since when a room or server waits for a sign from inside, and who added it."""

    since: datetime
    by: str


@dataclass(frozen=True)
class UnitRow:
    key: str
    name: str | None = None
    is_primary: bool = False
    state: State = "active"


@dataclass(frozen=True)
class SpaceRow:
    key: str
    unit_key: str
    platform: str
    native_id: str
    label: str | None = None
    takes_new_channels: bool = False
    location: bool = False
    ambient: bool = False
    state: State = "active"
    waiting: Waiting | None = None


@dataclass(frozen=True)
class RoomRow:
    """In a space, `location` and `ambient` are None where the room has them as the space does."""

    key: str
    unit_key: str
    platform: str
    space_key: str | None = None
    label: str | None = None
    location: bool | None = None
    ambient: bool | None = None
    proactive: bool = False
    is_home: bool = False
    is_voice: bool = False
    note: str | None = None
    state: State = "active"
    waiting: Waiting | None = None


@dataclass(frozen=True)
class AddressRow:
    platform: str
    native_id: str
    use: Use
    room_key: str | None = None
    is_main: bool = False
    space_key: str | None = None
    name: str | None = None
    category: str | None = None


@dataclass(frozen=True)
class PermitRow:
    resource_kind: Literal["unit", "space", "room"]
    resource_key: str
    audience: Literal["group", "private"]
    tool_server: str
    allowed: bool


@dataclass(frozen=True)
class RegistryRows:
    """Everything that is registered. Two of them are equal when the tables hold the same."""

    instance: str | None = None
    units: frozenset[UnitRow] = frozenset()
    spaces: frozenset[SpaceRow] = frozenset()
    rooms: frozenset[RoomRow] = frozenset()
    addresses: frozenset[AddressRow] = frozenset()
    permits: frozenset[PermitRow] = frozenset()

    def resources(self) -> frozenset[tuple[str, str]]:
        """The `(kind, key)` of everything a reference can name."""
        held = {("unit", unit.key) for unit in self.units}
        held |= {("space", space.key) for space in self.spaces}
        held |= {("room", room.key) for room in self.rooms}
        return frozenset(held | ({("instance", self.instance)} if self.instance else set()))

    def without_removed(self) -> RegistryRows:
        """Only what still exists. The rows of the rest stay, because entries point at them."""
        units = frozenset(row for row in self.units if row.state != "removed")
        spaces = frozenset(row for row in self.spaces if row.state != "removed")
        rooms = frozenset(row for row in self.rooms if row.state != "removed")
        there = {row.key for row in spaces} | {row.key for row in rooms}
        return replace(
            self, units=units, spaces=spaces, rooms=rooms,
            addresses=frozenset(row for row in self.addresses
                                if (row.room_key or row.space_key) in there),
            permits=frozenset(row for row in self.permits if row.resource_kind == "unit"
                              or row.resource_key in there))


@dataclass(frozen=True)
class NamedResource:
    """A resource that an access statement, a membership or a nickname names. A `raw` one holds a
    platform's own id, any of a room's, where a statement holds the key."""

    source: Literal["statement", "membership", "nickname"]
    kind: Literal["instance", "unit", "space", "room"]
    key: str
    raw: bool = False


#: Each table's rows by its primary key, parents first.
Keyed = dict[str, dict[tuple[str, ...], dict[str, object]]]


def keyed(rows: RegistryRows) -> Keyed:
    """The rows as their tables hold them, without who changed them last."""
    resources: dict[tuple[str, ...], dict[str, object]] = {}
    tables: Keyed = {"resource": resources}
    if rows.instance is not None:
        resources["instance", rows.instance] = {
            "kind": "instance", "key": rows.instance, "state": "active",
            "waiting_since": None, "waiting_for": None}
    kinds: tuple[tuple[str, Collection[UnitRow | SpaceRow | RoomRow]], ...] = (
        ("unit", rows.units), ("space", rows.spaces), ("room", rows.rooms))
    for kind, held in kinds:
        tables[kind] = {}
        for row in held:
            values = asdict(row)
            waiting = values.pop("waiting", None) or {"since": None, "by": None}
            resources[kind, row.key] = {
                "kind": kind, "key": row.key, "state": values.pop("state"),
                "waiting_since": waiting["since"], "waiting_for": waiting["by"]}
            tables[kind][row.key,] = values
    tables["platform_address"] = {
        (address.platform, address.native_id): asdict(address) for address in rows.addresses}
    tables["tool_permit"] = {
        (one.resource_kind, one.resource_key, one.audience, one.tool_server): asdict(one)
        for one in rows.permits}
    return tables


def row_differences(one: RegistryRows, other: RegistryRows, *, names: tuple[str, str]) -> list[str]:
    """Every row and column in which the two differ, by table and key: never a name or a note."""
    found = []
    held, others = keyed(one), keyed(other)
    for table, rows in held.items():
        for key in sorted(rows.keys() | others[table].keys()):
            where = f"{table} {' '.join(key)}"
            mine, theirs = rows.get(key), others[table].get(key)
            if mine is None or theirs is None:
                found.append(f"{where}: only in {names[mine is None]}")
                continue
            found += [f"{where}: {column} differs"
                      for column in mine if mine[column] != theirs[column]]
    return found


class RegistryTransaction(Protocol):
    """The registry held still for one change."""

    standing: RegistryRows
    #: What statements, memberships and nicknames name.
    named: Collection[NamedResource]
    #: The kind of the operation that changed the registry last.
    changed_by: str | None

    @property
    def lets_rooms_go(self) -> bool:
        """Whether a room was let go."""
        ...

    def rename_room(self, old: str, new: str) -> None:
        """From here on the room `old` goes by the key `new` and stays the same room."""
        ...

    async def let_room_go(self, key: str) -> None:
        """Mark a room as removed whose id means something else now. Without an id it is in no
        reading of the registry any more, and what happened still points at its row."""
        ...

    async def write_registry(self, wanted: RegistryRows, operation: OperationRecord) -> None: ...

    async def write_statements(
        self, *, add: Collection[Statement] = (), release: Collection[Statement] = (),
        operation_id: str,
    ) -> None: ...

    async def block_everyone(self, operation_id: str) -> None: ...

    async def announce(self, places: Collection[ResourceAddress]) -> None: ...

    async def reminders_in(self, rooms: Collection[tuple[str, str]]) -> int: ...


class RegistryRecord(Protocol):
    """Where the registry is kept. `changing` commits what was written when it ends well, or
    without `keep` takes it back."""

    async def read(self) -> RegistryRows: ...

    async def registry_revision(self) -> str | None:
        """Which change the registry is as it is by: another one after every change of it."""
        ...

    def changing(
        self, *, keep: bool = True,
    ) -> AbstractAsyncContextManager[RegistryTransaction]: ...
