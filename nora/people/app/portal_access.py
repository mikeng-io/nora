"""A request's portal scope comes from current managed permits and Nora topology."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from types import MappingProxyType

from nora.domain.access_contract import Action
from nora.domain.managed import (
    AccessQuestion,
    CheckResult,
    PersonLifecycle,
    PersonStanding,
    Verdict,
    check_unavailable,
    split_room_scope_id,
)
from nora.domain.managed_ports import BindingStore, TopologySource
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import PersonRef
from nora.people.app.managed_authority import AuthorityService


@dataclass(frozen=True)
class PortalAccess:
    people: MappingProxyType[str, PersonRef]
    rooms: frozenset[tuple[str, str]]
    units: MappingProxyType[str, str]
    person_units: MappingProxyType[str, frozenset[str]]


@dataclass(frozen=True)
class ViewerScopes:
    """One viewer's readable units and viewable rooms, answered in a single `check_many`."""

    units: frozenset[str]
    rooms: frozenset[tuple[str, str]]
    #: Units where the viewer holds `direct`.
    direct_units: frozenset[str] = frozenset()
    #: The unit each viewable room is in; a room with no unit is absent.
    room_units: MappingProxyType[tuple[str, str], str] = MappingProxyType({})


async def filter_viewable_scopes(
    *,
    scopes: Sequence[Scope],
    authority: AuthorityService,
    viewer: str,
    exclude_anyone: bool = False,
) -> frozenset[Scope]:
    """Ask `authority` in one `check_many` which of `scopes` `viewer` may view.
    When `exclude_anyone` is set, exclude scopes anyone may view; any unreachable verdict raises."""
    checkable = tuple(scopes)
    if not checkable:
        return frozenset()
    if exclude_anyone:
        questions = tuple(
            AccessQuestion(scope, asker, Action.VIEW)
            for scope in checkable
            for asker in (viewer, None)
        )
        results = await authority.check_many(questions)
        visible: set[Scope] = set()
        for idx, scope in enumerate(checkable):
            own = results[2 * idx]
            anyone = results[2 * idx + 1]
            if (
                own.verdict not in {Verdict.ALLOWED, Verdict.DENIED}
                or anyone.verdict not in {Verdict.ALLOWED, Verdict.DENIED}
            ):
                raise ValueError("scope authority is unavailable")
            if own.allowed and not anyone.allowed:
                visible.add(scope)
        return frozenset(visible)
    results = await authority.check_many(
        tuple(AccessQuestion(scope, viewer, Action.VIEW) for scope in checkable)
    )
    visible = set()
    for scope, result in zip(checkable, results, strict=True):
        if result.verdict not in {Verdict.ALLOWED, Verdict.DENIED}:
            raise ValueError("scope authority is unavailable")
        if result.allowed:
            visible.add(scope)
    return frozenset(visible)


async def viewable_scopes(
    *,
    topology: TopologySource,
    authority: AuthorityService,
    viewer: str,
    kinds: frozenset[ScopeKind],
    exclude_anyone: bool = False,
) -> tuple[tuple[Scope, ...], frozenset[Scope]]:
    """Ask `authority` in one `check_many` which topology scopes of `kinds` `viewer` may view.
    When `exclude_anyone` is set, also ask for an unresolved viewer in the same question and
    exclude scopes anyone may view. Any unreachable verdict raises ValueError."""
    scopes = await topology.scopes()
    checkable = tuple(scope for scope in scopes if scope.kind in kinds)
    visible = await filter_viewable_scopes(
        scopes=checkable,
        authority=authority,
        viewer=viewer,
        exclude_anyone=exclude_anyone,
    )
    return scopes, visible


async def named_viewable_rooms(
    viewer: str,
    *,
    topology: TopologySource,
    authority: AuthorityService,
) -> frozenset[tuple[str, str]] | CheckResult:
    """Return the `(platform, conversation_id)` rooms that name `viewer` — viewable by `viewer`
    and not viewable by anyone — in one `check_many`, without loading people or units."""
    try:
        _, visible = await viewable_scopes(
            topology=topology,
            authority=authority,
            viewer=viewer,
            kinds=frozenset({ScopeKind.ROOM}),
            exclude_anyone=True,
        )
        return frozenset(split_room_scope_id(scope.id) for scope in visible)
    except Exception as error:  # noqa: BLE001 — never substitute an empty set for missing authority
        logging.getLogger(__name__).error(
            "named room access unavailable: %s", type(error).__name__,
        )
        return check_unavailable("room-access-unavailable")


async def viewer_scopes(
    viewer: str,
    *,
    topology: TopologySource,
    authority: AuthorityService,
) -> ViewerScopes | CheckResult:
    """Return `viewer`'s readable units and viewable rooms (including rooms anyone may view)
    in one `check_many`, without loading people."""
    try:
        scopes = await topology.scopes()
        unit_scopes = tuple(scope for scope in scopes if scope.kind is ScopeKind.UNIT)
        room_scopes = tuple(scope for scope in scopes if scope.kind is ScopeKind.ROOM)
        if not unit_scopes and not room_scopes:
            return ViewerScopes(units=frozenset(), rooms=frozenset())
        questions = (
            *(AccessQuestion(scope, viewer, Action.VIEW) for scope in unit_scopes),
            *(AccessQuestion(scope, viewer, Action.DIRECT) for scope in unit_scopes),
            *(AccessQuestion(scope, viewer, Action.VIEW) for scope in room_scopes),
        )
        results = await authority.check_many(questions)
        for result in results:
            if result.verdict not in {Verdict.ALLOWED, Verdict.DENIED}:
                raise ValueError("scope authority is unavailable")
        n_units = len(unit_scopes)
        unit_view = results[:n_units]
        unit_direct = results[n_units : 2 * n_units]
        room_view = results[2 * n_units :]
        units: set[str] = {
            scope.id
            for scope, view, direct in zip(unit_scopes, unit_view, unit_direct, strict=True)
            if view.allowed or direct.allowed
        }
        rooms: set[tuple[str, str]] = set()
        room_units: dict[tuple[str, str], str] = {}
        for scope, res in zip(room_scopes, room_view, strict=True):
            if not res.allowed:
                continue
            room = split_room_scope_id(scope.id)
            rooms.add(room)
            parent = await topology.parent_of(scope)
            if parent is not None:
                if parent.kind is not ScopeKind.UNIT or parent not in scopes:
                    raise ValueError("invalid room containment")
                units.add(parent.id)
                room_units[room] = parent.id
        direct_units = frozenset(
            scope.id for scope, direct in zip(unit_scopes, unit_direct, strict=True)
            if direct.allowed
        )
        return ViewerScopes(
            units=frozenset(units), rooms=frozenset(rooms), direct_units=direct_units,
            room_units=MappingProxyType(room_units),
        )
    except Exception as error:  # noqa: BLE001 — never substitute empty scopes for missing authority
        logging.getLogger(__name__).error(
            "viewer scope access unavailable: %s", type(error).__name__,
        )
        return check_unavailable("graph-access-unavailable")


class PortalScopes:
    def __init__(self, bindings: BindingStore, topology: TopologySource,
                 authority: AuthorityService) -> None:
        self._bindings = bindings
        self._topology = topology
        self._authority = authority

    async def snapshot(self, viewer: str) -> PortalAccess | CheckResult:
        try:
            return await self._snapshot(viewer)
        except Exception as error:  # noqa: BLE001 — never substitute a file roster for missing authority
            logging.getLogger(__name__).error("portal scope unavailable: %s", type(error).__name__)
            return check_unavailable("portal-scope-unavailable")

    async def _snapshot(self, viewer: str) -> PortalAccess:
        scopes, allowed_scopes = await viewable_scopes(
            topology=self._topology,
            authority=self._authority,
            viewer=viewer,
            kinds=frozenset({ScopeKind.UNIT, ScopeKind.ROOM}),
        )
        rooms: set[tuple[str, str]] = set()
        units: dict[str, str] = {}
        visible: set[Scope] = set(allowed_scopes)
        parents: dict[Scope, Scope | None] = {}
        for scope in allowed_scopes:
            parents[scope] = await self._topology.parent_of(scope)
            if scope.kind is ScopeKind.ROOM:
                rooms.add(split_room_scope_id(scope.id))
                parent = parents[scope]
                if parent is not None:
                    if parent.kind is not ScopeKind.UNIT or parent not in scopes:
                        raise ValueError("invalid room containment")
                    visible.add(parent)
        for unit_scope in tuple(visible):
            if unit_scope.kind is not ScopeKind.UNIT:
                continue
            workspace = await self._topology.parent_of(unit_scope)
            if (workspace is None or workspace.kind is not ScopeKind.WORKSPACE
                    or workspace not in scopes):
                raise ValueError("invalid unit containment")
            units[unit_scope.id] = workspace.id
        people: dict[str, PersonRef] = {}
        person_units: dict[str, set[str]] = {viewer: set(units)}
        rosters = await self._bindings.rosters_of(visible)
        standings = await self._bindings.standings_of({viewer, *(
            member.person_id for members in rosters.values() for member in members)})
        self._person(standings.get(viewer), people)
        for scope in visible:
            parent = parents.get(scope)
            unit = scope.id if scope.kind is ScopeKind.UNIT else (
                parent.id if parent is not None else None)
            for member in rosters[scope]:
                standing = standings.get(member.person_id)
                canonical = self._person(standing, people)
                if unit is not None and canonical in people:
                    person_units.setdefault(canonical, set()).add(unit)
        return PortalAccess(MappingProxyType(people), frozenset(rooms), MappingProxyType(units),
            MappingProxyType({pid: frozenset(value) for pid, value in person_units.items()}))

    @staticmethod
    def _person(standing: PersonStanding | None, people: dict[str, PersonRef]) -> str:
        """The person's canonical id; kept in `people` when active."""
        if standing is None:
            raise ValueError("missing scoped person")
        if standing.held:
            raise ValueError("identity publication incomplete")
        person = standing.person
        if person.lifecycle is PersonLifecycle.ACTIVE:
            people[person.person_id] = PersonRef(
                person.person_id, person.display_name or person.person_id)
        return person.person_id
