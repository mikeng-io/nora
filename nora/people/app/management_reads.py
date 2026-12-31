"""Self-scoped management read use cases for a signed-in person."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import unquote

from nora.domain.access_contract import (
    RegisteredResource,
    ResourceKind,
    ResourceRegistry,
)
from nora.domain.api import Caller, CallerKind
from nora.domain.identity import room_handle
from nora.domain.managed import (
    ManagedAccount,
    ManagedPerson,
    Outcome,
    Verdict,
    complete,
    room_scope_id,
    unavailable,
)
from nora.domain.managed_ports import BindingStore, TopologySource
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import PolicyRegistry, readable_key
from nora.domain.rollup import room_key
from nora.people.app.authentication import active_canonical_person
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.managed_ops import bound_records
from nora.people.app.portal_access import filter_viewable_scopes

log = logging.getLogger("nora.people.management_reads")

RoomLabel = Callable[[str, str], str]
#: What people are shown a unit as, by its key.
UnitLabel = Callable[[str], str]


@dataclass(frozen=True)
class ViewableRoom:
    """One group room a person may view, identified only by its opaque room handle."""

    id: str
    name: str | None
    platform: str
    unit: str
    unit_name: str
    #: Whether that is the primary unit, whose things alone a portal message can be about.
    unit_primary: bool
    #: The name of the server the room is in; None for a room in none.
    server: str | None = None


def _decode_room_address(key: str) -> tuple[str, str] | None:
    """Decode a group-room resource key into `(platform, primary_id)` or None when malformed."""
    raw_platform, sep, raw_primary_id = key.partition("/")
    if not sep:
        return None
    platform = unquote(raw_platform)
    primary_id = unquote(raw_primary_id)
    if not platform.strip() or not primary_id.strip():
        return None
    return platform, primary_id


def _unit_key_of(resource: RegisteredResource, registry: ResourceRegistry) -> str | None:
    """Resolve a live group room's owning unit key through its unit or space parent."""
    parent_addr = resource.parent
    if parent_addr is None:
        return None
    parent = registry.lookup(parent_addr)
    if parent is None or parent.retired:
        return None
    if parent.address.kind is ResourceKind.SPACE:
        if parent.parent is None:
            return None
        parent = registry.lookup(parent.parent)
        if parent is None or parent.retired:
            return None
    if parent.address.kind is not ResourceKind.UNIT:
        return None
    return "" if parent.address.key == "/" else unquote(parent.address.key)


async def read_own_identity(
    caller: Caller,
    *,
    bindings: BindingStore,
) -> tuple[Outcome, ManagedPerson | None]:
    """Read the authenticated caller's own active canonical identity record."""
    if caller.kind is not CallerKind.PERSON or caller.person_id is None:
        return unavailable("non-person-caller"), None
    try:
        verdict, person = await active_canonical_person(bindings, caller.person_id)
    except Exception as exc:  # noqa: BLE001 — fail closed without logging caller values
        log.error("identity read unavailable: %s", type(exc).__name__)
        return unavailable("identity-unavailable"), None
    if verdict is not Verdict.ALLOWED or person is None:
        return unavailable("caller-changed"), None
    return complete(), person


async def list_own_accounts(
    caller: Caller,
    *,
    bindings: BindingStore,
) -> tuple[Outcome, tuple[ManagedAccount, ...] | None]:
    """List the caller's bound accounts with their stable ids, rechecking caller state last."""
    if caller.kind is not CallerKind.PERSON or caller.person_id is None:
        return unavailable("non-person-caller"), None
    try:
        records = await bound_records(bindings, caller.person_id)
        verdict, _ = await active_canonical_person(bindings, caller.person_id)
    except Exception as exc:  # noqa: BLE001 — fail closed without logging identifiers
        log.error("accounts read unavailable: %s", type(exc).__name__)
        return unavailable("accounts-unavailable"), None
    if verdict is not Verdict.ALLOWED:
        return unavailable("caller-changed"), None
    ordered = tuple(
        sorted(records.values(), key=lambda entry: (entry.platform, entry.account_id))
    )
    return complete(), ordered


async def viewed_rooms(
    person: str, *, bindings: BindingStore, topology: TopologySource, authority: AuthorityService,
    room_label: RoomLabel,
) -> tuple[ViewableRoom, ...] | None:
    """The group rooms `person` may view now, however they ask; None where that cannot be told."""
    _, found = await list_own_rooms(
        Caller(CallerKind.PERSON, person_id=person), bindings=bindings, topology=topology,
        authority=authority, room_label=room_label)
    return found


async def list_own_rooms(
    caller: Caller,
    *,
    bindings: BindingStore,
    topology: TopologySource,
    authority: AuthorityService,
    room_label: RoomLabel,
    server_label: RoomLabel | None = None, unit_label: UnitLabel = readable_key,
) -> tuple[Outcome, tuple[ViewableRoom, ...] | None]:
    """List every registered group room the caller may view in one batched authority check."""
    if caller.kind is not CallerKind.PERSON or caller.person_id is None:
        return unavailable("non-person-caller"), None
    try:
        registry = await topology.registry()
        failures_before = (
            registry.discovery_failures if isinstance(registry, PolicyRegistry) else 0
        )
        resources = registry.registered()
        if isinstance(registry, PolicyRegistry) and (
            not registry.discovery_complete
            or registry.discovery_failures != failures_before
        ):
            return unavailable("room-discovery-unavailable"), None
        candidates: dict[Scope, tuple[RegisteredResource, str, str]] = {}
        for resource in resources:
            if resource.address.kind is not ResourceKind.GROUP_ROOM or resource.retired:
                continue
            decoded = _decode_room_address(resource.address.key)
            if decoded is None:
                return unavailable("invalid-room-address"), None
            platform, primary_id = decoded
            scope = Scope(ScopeKind.ROOM, room_scope_id(platform, primary_id))
            candidates.setdefault(scope, (resource, platform, primary_id))
        visible = await filter_viewable_scopes(
            scopes=tuple(candidates),
            authority=authority,
            viewer=caller.person_id,
            exclude_anyone=False,
        )
        rooms: list[ViewableRoom] = []
        primary = registry.primary_unit()
        for scope in visible:
            resource, platform, primary_id = candidates[scope]
            unit = _unit_key_of(resource, registry)
            if unit is None:
                return unavailable("invalid-room-containment"), None
            name = room_label(platform, primary_id) or None
            rooms.append(
                ViewableRoom(
                    id=room_handle(room_key(platform, primary_id)),
                    name=name,
                    platform=platform,
                    unit=unit, unit_name=unit_label(unit),
                    unit_primary=primary is not None and unit == unquote(primary.key),
                    server=(server_label(platform, primary_id) or None) if server_label else None,
                )
            )
        if isinstance(registry, PolicyRegistry) and (
            not registry.discovery_complete
            or registry.discovery_failures != failures_before
        ):
            return unavailable("room-discovery-unavailable"), None
        verdict, _ = await active_canonical_person(bindings, caller.person_id)
    except Exception as exc:  # noqa: BLE001 — fail closed without logging room keys
        log.error("rooms read unavailable: %s", type(exc).__name__)
        return unavailable("rooms-unavailable"), None
    if verdict is not Verdict.ALLOWED:
        return unavailable("caller-changed"), None
    ordered = tuple(sorted(rooms, key=lambda entry: (entry.unit, entry.platform, entry.id)))
    return complete(), ordered
