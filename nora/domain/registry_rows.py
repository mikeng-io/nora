"""The resource registry as it is stored (`docs/design/identity/resources.md`): one value for
everything the tables hold, so that a change is made and checked whole."""

from __future__ import annotations

from collections.abc import Collection
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict, dataclass
from typing import Literal, Protocol

from nora.domain.managed import OperationRecord

State = Literal["active", "waiting", "retired"]
Use = Literal["room", "music", "excluded"]

NOTE_LENGTH = 200
CHAT_PLATFORMS = frozenset({"signal", "discord", "whatsapp", "instagram", "telegram"})


class RegistryRefusedError(Exception):
    """A change of the registry that is refused whole. Each reason names keys and ids alone."""

    def __init__(self, *reasons: str) -> None:
        super().__init__("\n".join(reasons))
        self.reasons = reasons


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
            "kind": "instance", "key": rows.instance, "state": "active"}
    kinds: tuple[tuple[str, Collection[UnitRow | SpaceRow | RoomRow]], ...] = (
        ("unit", rows.units), ("space", rows.spaces), ("room", rows.rooms))
    for kind, held in kinds:
        tables[kind] = {}
        for row in held:
            values = asdict(row)
            resources[kind, row.key] = {
                "kind": kind, "key": row.key, "state": values.pop("state")}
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

    async def write_registry(self, wanted: RegistryRows, operation: OperationRecord) -> None: ...


class RegistryRecord(Protocol):
    """Where the registry is kept. `changing` commits what was written when it ends well, or
    without `keep` takes it back."""

    def changing(
        self, *, keep: bool = True,
    ) -> AbstractAsyncContextManager[RegistryTransaction]: ...
