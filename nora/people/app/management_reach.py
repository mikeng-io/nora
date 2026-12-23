"""The resources within a person's management reach, and the statements standing on one of
them (`docs/design/identity/access.md#reading-access`): statements, never verdicts."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import TypeVar
from urllib.parse import unquote

from nora.domain.access_contract import (
    ANYONE,
    MANAGEMENT_ACTIONS,
    Action,
    Effect,
    Identity,
    RegisteredResource,
    ResourceAddress,
    ResourceKind,
    SourceKind,
    Statement,
    Subject,
)
from nora.domain.api import Caller, CallerKind
from nora.domain.changes import Change, ChangeView
from nora.domain.identity import room_handle
from nora.domain.managed import (
    AccessQuestion,
    ManagedError,
    Outcome,
    Verdict,
    complete,
    room_scope_id,
    split_room_scope_id,
    unavailable,
)
from nora.domain.managed_ports import (
    BindingStore,
    HeldStatement,
    StatementReads,
    TopologySource,
)
from nora.domain.management import OperationError, Scope, ScopeKind
from nora.domain.observations import object_handle
from nora.domain.resource_registry import (
    Conversation,
    PolicyRegistry,
    room_address,
    space_address,
    unit_address,
    workspace_address,
)
from nora.domain.rollup import room_key
from nora.people.app.managed_authority import AuthorityService
from nora.people.domain.statement_record import StatementRecord

log = logging.getLogger("nora.people.management_reach")

T = TypeVar("T")

_ASKED = tuple(sorted(MANAGEMENT_ACTIONS, key=lambda action: action.value))
_ACCESS = frozenset({Action.SPEAK, Action.VIEW})
_KIND_NAMES = MappingProxyType({
    ResourceKind.WORKSPACE: "workspace", ResourceKind.UNIT: "unit",
    ResourceKind.SPACE: "space", ResourceKind.GROUP_ROOM: "room",
})
_SUBJECT_OPS = frozenset({"grant_access", "revoke_access", "delegate", "revoke_delegation"})


@dataclass(frozen=True)
class RoomSettings:
    """A group room's settings as `resources.md` lists them, none that holds a platform id."""

    purpose: str | None
    ambient: bool
    tools: tuple[str, ...]
    location: bool
    home_room: bool
    proactive: bool
    voice: bool


@dataclass(frozen=True)
class ReachedResource:
    """One resource within reach; `parent` is None when the parent is outside it."""

    id: str
    kind: str
    name: str | None
    parent: str | None
    actions: frozenset[Action]
    platform: str | None
    discovered: bool
    retired: bool
    #: False for a space whose channels could not be listed, or a discovered room of one in reach.
    listed: bool
    settings: RoomSettings | None
    address: ResourceAddress
    #: For a unit only: whether it is the primary unit, where `direct` is decided.
    primary: bool | None = None


@dataclass(frozen=True)
class Reach:
    """What the caller manages, from one batched question to the grant store."""

    resources: tuple[ReachedResource, ...]
    partial: bool
    #: Whether the caller may manage grants on the primary unit or its workspace.
    direct_readable: bool
    #: The primary unit and its workspace: the only places a `direct` statement stands.
    direct_places: frozenset[ResourceAddress]
    #: Each space and group room by its platform and the platform's own id for it.
    lists: Mapping[tuple[str, str], tuple[ResourceAddress, ...]]
    questions: tuple[AccessQuestion, ...]
    verdicts: tuple[Verdict, ...]

    def find(self, resource_id: str) -> ReachedResource | None:
        return next((item for item in self.resources if item.id == resource_id), None)

    def id_of(self, address: ResourceAddress) -> str | None:
        return next((item.id for item in self.resources if item.address == address), None)


@dataclass(frozen=True)
class ShownSource:
    """Authored, or derived from a member list, naming its resource only within reach."""

    kind: str
    resource: str | None = None


@dataclass(frozen=True)
class ShownStatement:
    holder: Subject
    name: str
    action: Action
    effect: Effect
    sources: tuple[ShownSource, ...]
    since: datetime
    in_force: bool
    #: What the reader may read for this holder on this resource, as `revision_of` names it.
    revision: str


#: The revision where nothing the reader may read stands for a subject on a resource.
NOTHING_STANDS = "nothing"


def revision_of(statements: Iterable[Statement]) -> str:
    """Names what `statements` say, one subject's readable ones on one resource: a change to any
    action, effect or kind of source there is another revision."""
    lines = sorted({
        f"{item.action.value}|{item.effect.value}|{item.source.kind.value}"
        for item in statements
    })
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:32] if lines else NOTHING_STANDS


def _parts(address: ResourceAddress) -> tuple[str, str]:
    platform, _, rest = address.key.partition("/")
    return unquote(platform), unquote(rest)


def resource_id(address: ResourceAddress) -> str:
    """A room's id is the one the rooms list uses; every other kind is digested the same way."""
    if address.kind is ResourceKind.GROUP_ROOM:
        return room_handle(room_key(*_parts(address)))
    return object_handle(_KIND_NAMES[address.kind], address.key)


def scope_of(address: ResourceAddress) -> Scope | None:
    try:
        if address.kind is ResourceKind.WORKSPACE:
            return Scope(ScopeKind.WORKSPACE, unquote(address.key))
        if address.kind is ResourceKind.UNIT:
            return Scope(ScopeKind.UNIT, "" if address.key == "/" else unquote(address.key))
        platform, rest = _parts(address)
        if address.kind is ResourceKind.SPACE:
            return Scope(ScopeKind.SPACE, f"{platform}/{rest}")
        return Scope(ScopeKind.ROOM, room_scope_id(platform, rest))
    except (ValueError, ManagedError):
        return None


def id_named(scope: Scope) -> str:
    """The id of the resource `scope_of` made `scope` from, also once it is gone."""
    if scope.kind is ScopeKind.WORKSPACE:
        return resource_id(workspace_address(scope.id))
    if scope.kind is ScopeKind.UNIT:
        return resource_id(unit_address(scope.id))
    named = split_room_scope_id(scope.id)
    return resource_id(
        space_address(*named) if scope.kind is ScopeKind.SPACE else room_address(*named))


def _settings(entry: Conversation | None) -> RoomSettings | None:
    if entry is None:
        return None
    # A discovered room carries its space's note, which is about the whole server.
    purpose = None if entry.discovered else entry.description or None
    return RoomSettings(
        purpose=purpose, ambient=entry.ambient, tools=tuple(sorted(entry.tools)),
        location=entry.location, home_room=entry.home_room, proactive=entry.proactive,
        voice=entry.voice,
    )


def _describe(
    held: RegisteredResource, entry: Conversation | None, *, parent: str | None,
    actions: frozenset[Action], unlisted: frozenset[ResourceAddress],
    primary: ResourceAddress | None,
) -> ReachedResource:
    kind = held.address.kind
    platform, _ = _parts(held.address)
    if kind in (ResourceKind.WORKSPACE, ResourceKind.UNIT):
        name: str | None = None if held.address.key == "/" else unquote(held.address.key)
    else:
        name = entry.label if entry is not None and entry.label else None
    room = kind is ResourceKind.GROUP_ROOM
    discovered = room and entry is not None and entry.discovered
    # A discovered room is known from its space's listing; a space outside reach is not told of.
    listing = held.parent if discovered and parent is not None else held.address
    return ReachedResource(
        id=resource_id(held.address), kind=_KIND_NAMES[kind], name=name, parent=parent,
        actions=actions,
        platform=platform if kind in (ResourceKind.SPACE, ResourceKind.GROUP_ROOM) else None,
        discovered=discovered, retired=held.retired,
        listed=listing not in unlisted, settings=_settings(entry) if room else None,
        address=held.address,
        primary=held.address == primary if kind is ResourceKind.UNIT else None,
    )


async def read_reach(
    caller: Caller, *, topology: TopologySource, authority: AuthorityService,
) -> tuple[Outcome, Reach | None]:
    """Ask the grant store once which management actions the caller holds on every live
    resource; any answer it could not give leaves the whole reach unavailable."""
    if caller.kind is not CallerKind.PERSON or caller.person_id is None:
        return unavailable("non-person-caller"), None
    registry = await topology.registry()
    if not isinstance(registry, PolicyRegistry):
        return unavailable("registry-undescribed"), None
    described = tuple(
        (held, entry) for held, entry in registry.described()
        if held.address.kind is not ResourceKind.DIRECT_ROOM
    )
    unlisted = registry.unlisted_spaces
    live: dict[ResourceAddress, Scope] = {}
    for held, _ in described:
        if not held.retired:
            scope = scope_of(held.address)
            if scope is None:
                return unavailable("invalid-resource-address"), None
            live[held.address] = scope
    questions = tuple(
        AccessQuestion(scope, caller.person_id, action)
        for scope in live.values() for action in _ASKED
    )
    results = await authority.check_many(questions)
    verdicts = tuple(result.verdict for result in results)
    if any(verdict not in (Verdict.ALLOWED, Verdict.DENIED) for verdict in verdicts):
        return unavailable("reach-unavailable"), None
    held_actions = {
        address: frozenset(
            action for offset, action in enumerate(_ASKED)
            if verdicts[index * len(_ASKED) + offset] is Verdict.ALLOWED
        )
        for index, address in enumerate(live)
    }
    reached: dict[ResourceAddress, frozenset[Action]] = {
        address: actions for address, actions in held_actions.items() if actions
    }
    for held, _ in described:
        # A retired room is reached through its live parent, as its statements would be.
        if held.retired and held.parent in reached:
            reached[held.address] = reached[held.parent]
    unlisted |= registry.unlisted_spaces
    primary = registry.primary_unit()
    resources = sorted(
        (
            _describe(
                held, entry, actions=reached[held.address], unlisted=unlisted, primary=primary,
                parent=resource_id(held.parent) if held.parent in reached else None,
            )
            for held, entry in described if held.address in reached
        ),
        key=lambda item: item.id,
    )
    lists: dict[tuple[str, str], list[ResourceAddress]] = {}
    for held, _ in described:
        if held.address.kind in (ResourceKind.SPACE, ResourceKind.GROUP_ROOM):
            lists.setdefault(_parts(held.address), []).append(held.address)
    primary_held = registry.lookup(primary) if primary is not None else None
    places = frozenset(
        place for place in (primary, primary_held.parent if primary_held is not None else None)
        if place is not None
    )
    return complete(), Reach(
        resources=tuple(resources),
        partial=any(address in reached for address in unlisted),
        direct_readable=any(
            Action.MANAGE_GRANTS in held_actions.get(place, frozenset()) for place in places
        ),
        direct_places=places,
        lists=MappingProxyType({key: tuple(value) for key, value in lists.items()}),
        questions=questions,
        verdicts=verdicts,
    )


async def still_held(reach: Reach, *, authority: AuthorityService) -> bool:
    """Ask the same questions again before release: an action lost meanwhile releases nothing."""
    results = await authority.check_many(reach.questions)
    return tuple(result.verdict for result in results) == reach.verdicts


async def read_by_management(
    caller: Caller, read: Callable[[bool], Awaitable[T]], *, topology: TopologySource,
    authority: AuthorityService,
) -> tuple[Outcome, T | None]:
    """What `read` finds, told whether the caller holds a management action anywhere. What it finds
    for one who does is released only if they still hold it; when nobody can tell, nothing is
    read."""
    outcome, reach = await read_reach(caller, topology=topology, authority=authority)
    if reach is None:
        return outcome, None
    manages = bool(reach.resources)
    found = await read(manages)
    if manages and not await still_held(reach, authority=authority):
        return unavailable("reach-changed"), None
    return complete(), found


_SEEN = frozenset({Action.MANAGE_GRANTS, Action.DELEGATE})


def _readable(action: Action, asked: ReachedResource, reach: Reach) -> bool:
    if action in _ACCESS:
        return bool(asked.actions & _SEEN)
    if action is Action.DIRECT:
        return reach.direct_readable and asked.address in reach.direct_places
    return Action.DELEGATE in asked.actions


def readable_actions(asked: ReachedResource, reach: Reach) -> frozenset[Action]:
    """The actions whose statements the caller may read on `asked`: the one rule every read
    of statements applies, none where the caller may read nothing."""
    return frozenset(action for action in Action if _readable(action, asked, reach))


def below(top: ReachedResource, reach: Reach) -> tuple[ReachedResource, ...]:
    """`top` and what `resources` shows beneath it, parent by parent: a resource whose parent
    is out of reach starts a tree of its own, so nothing tells of what lies between."""
    parents = {item.id: item.parent for item in reach.resources}
    found = []
    for item in reach.resources:
        rid: str | None = item.id
        while rid is not None and rid != top.id:
            rid = parents.get(rid)
        if rid is not None:
            found.append(item)
    return tuple(found)


def _source(
    raw: HeldStatement, reach: Reach, services: Mapping[str, frozenset[str]],
) -> ShownSource:
    """A member list is named only on the one platform its sync service stands for."""
    source = raw.statement.source
    if source.kind is SourceKind.AUTHORED:
        return ShownSource("authored")
    try:
        prefix, _, body = (source.roster or "").partition(":")
        service, collection = json.loads(body) if prefix == "sync" else (None, None)
    except (ValueError, TypeError):
        service, collection = None, None
    platforms = services.get(service, frozenset()) if isinstance(service, str) else frozenset()
    places: tuple[ResourceAddress, ...] = ()
    if len(platforms) == 1 and isinstance(collection, str):
        places = reach.lists.get((next(iter(platforms)), collection), ())
    return ShownSource("member_list", reach.id_of(places[0]) if len(places) == 1 else None)


async def pending_on(
    record: StatementRecord, bindings: BindingStore, topology: TopologySource,
    places: frozenset[ResourceAddress],
) -> Mapping[ResourceAddress, frozenset[Subject]] | None:
    """Subjects unpublished on each place (any block, an open operation there); None is
    unknown. An operation on another place is never read beyond where it stands."""
    blocked = frozenset(await record.blocked_subjects())
    pending: dict[ResourceAddress, set[Subject]] = {place: set(blocked) for place in places}
    for operation in await bindings.incomplete_operations():
        if operation.kind not in _SUBJECT_OPS:
            continue
        snapshot = operation.snapshot
        target = snapshot.get("target_scope")
        if not isinstance(target, Mapping):
            return None
        try:
            scope = Scope(ScopeKind(target.get("kind")), str(target.get("id", "")))
        except (ValueError, OperationError):
            return None
        place = await topology.address_of(scope)
        if place not in pending:
            continue
        if "subject" not in snapshot:
            return None
        subject = snapshot["subject"]
        if subject is None:
            if operation.kind == "revoke_access":
                return None
            pending[place].add(ANYONE)
        elif isinstance(subject, str) and subject.strip() == subject and subject:
            pending[place].add(Identity(subject))
        else:
            return None
    return MappingProxyType({place: frozenset(held) for place, held in pending.items()})


def _source_order(source: ShownSource) -> tuple[str, bool, str]:
    return source.kind, source.resource is None, source.resource or ""


def shown_on(
    asked: ReachedResource, rows: tuple[HeldStatement, ...], reach: Reach,
    services: Mapping[str, frozenset[str]], pending: frozenset[Subject],
) -> list[ShownStatement]:
    """The rows standing on `asked` that the caller may read, each statement once under its
    holder with all of its sources."""
    readable = readable_actions(asked, reach)
    grouped: dict[tuple[Subject, Action, Effect], list[HeldStatement]] = {}
    own: dict[Subject, list[Statement]] = {}
    for row in rows:
        statement = row.statement
        if statement.resource == asked.address and statement.action in readable:
            grouped.setdefault((row.holder, statement.action, statement.effect), []).append(row)
            own.setdefault(row.holder, []).append(statement)
    revisions = {holder: revision_of(held) for holder, held in own.items()}
    shown = []
    for (holder, action, effect), held in grouped.items():
        sources = {_source(row, reach, services) for row in held}
        shown.append(ShownStatement(
            holder=holder, name=held[0].name, action=action, effect=effect,
            sources=tuple(sorted(sources, key=_source_order)),
            since=min(row.since for row in held),
            in_force=not asked.retired and not any(
                {row.statement.subject, row.holder} & pending for row in held),
            revision=revisions[holder],
        ))
    return shown


def statement_key(item: ShownStatement) -> tuple[str, str, str]:
    """The order of a statements answer and its cursor's place: *anyone* first."""
    holder = item.holder.id if isinstance(item.holder, Identity) else ""
    return holder, item.action.value, item.effect.value


async def list_statements(
    caller: Caller, resource: str, *, topology: TopologySource, authority: AuthorityService,
    reads: StatementReads, record: StatementRecord, bindings: BindingStore,
    services: Mapping[str, frozenset[str]],
) -> tuple[Outcome, tuple[ShownStatement, ...] | None]:
    """The statements standing on one resource within reach that the caller may read, each
    once under its holder with all of its sources. Complete with None is nothing found."""
    outcome, reach = await read_reach(caller, topology=topology, authority=authority)
    if reach is None:
        return outcome, None
    asked = reach.find(resource)
    if asked is None or not readable_actions(asked, reach):
        return complete(), None
    rows = await reads.statements_on(asked.address)
    pending = await pending_on(record, bindings, topology, frozenset({asked.address}))
    if pending is None:
        return unavailable("publication-unknown"), None
    shown = shown_on(asked, rows, reach, services, pending[asked.address])
    if not await still_held(reach, authority=authority):
        return unavailable("reach-changed"), None
    return complete(), tuple(sorted(shown, key=statement_key))


@dataclass(frozen=True)
class ManagingView:
    """What one person manages at one moment, and which statements they may read there."""

    actions: Mapping[ResourceAddress, frozenset[Action]]
    readable: Mapping[ResourceAddress, frozenset[Action]]

    def _held(self) -> set[tuple[ResourceAddress, Action, bool]]:
        return {(place, action, reads)
                for reads, held in ((False, self.actions), (True, self.readable))
                for place, actions in held.items() for action in actions}

    def sees(self, change: Change) -> bool:
        """Whether a statement of one of the changed actions there is theirs to read."""
        kind, key, *actions = change.scope
        readable = self.readable.get(ResourceAddress(ResourceKind(kind), key), frozenset())
        return any(action.value in actions for action in readable)

    def lost_since(self, earlier: ChangeView) -> bool:
        return not isinstance(earlier, ManagingView) or bool(earlier._held() - self._held())

    def gained_since(self, earlier: ChangeView) -> bool:
        return not isinstance(earlier, ManagingView) or bool(self._held() - earlier._held())


class ManagingChangeAudience:
    """Satisfies `nora.domain.changes.ChangeAudience` for what is managed: whoever manages
    nothing reaches nothing here, so no notice of this feed is ever theirs."""

    def __init__(self, *, topology: TopologySource, authority: AuthorityService) -> None:
        self._topology = topology
        self._authority = authority

    async def reach(self, person_id: str) -> ManagingView | None:
        try:
            _, reach = await read_reach(
                Caller(CallerKind.PERSON, person_id=person_id),
                topology=self._topology, authority=self._authority)
        except Exception as exc:  # noqa: BLE001 — fail closed without logging resource keys
            log.error("managing audience unavailable: %s", type(exc).__name__)
            return None
        if reach is None:
            return None
        return ManagingView(
            {item.address: item.actions for item in reach.resources},
            {item.address: readable_actions(item, reach) for item in reach.resources})
