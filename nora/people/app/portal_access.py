"""What a viewer may read comes from current managed permits and Nora topology."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from types import MappingProxyType

from nora.domain.access_contract import Action
from nora.domain.managed import (
    AccessQuestion,
    CheckResult,
    Verdict,
    check_unavailable,
    split_room_scope_id,
)
from nora.domain.managed_ports import TopologySource
from nora.domain.management import Scope, ScopeKind
from nora.people.app.managed_authority import AuthorityService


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
