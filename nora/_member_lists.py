"""The member lists a managed person is on now, each in a unit the settings still name. A room
that cannot be placed now raises: it is not absent."""

from __future__ import annotations

from collections.abc import Collection

from nora.domain.managed import MembershipState, SourceObservation
from nora.domain.managed_ports import BindingStore, TopologySource
from nora.domain.management import Scope, ScopeKind


async def _current(
    bindings: BindingStore, topology: TopologySource, canonical: str,
) -> tuple[Scope, ...]:
    await topology.refresh()  # somebody is let in, or their sign-ins end, by where each lies
    return tuple(held.scope for held in await bindings.memberships_for(canonical)
                 if held.state is MembershipState.MEMBER)


async def _unit_of(topology: TopologySource, member_scope: Scope) -> str | None:
    scope = (await topology.parent_of(member_scope)
             if member_scope.kind is ScopeKind.ROOM else member_scope)
    if (scope is not None and scope.kind is ScopeKind.UNIT
            and await topology.scope_exists(scope)):
        return scope.id
    return None


async def member_lists(
    bindings: BindingStore, topology: TopologySource, canonical: str,
) -> frozenset[tuple[Scope, str]]:
    """Every one of them, with the unit it belongs to."""
    return frozenset([(scope, unit) for scope in await _current(bindings, topology, canonical)
                      if (unit := await _unit_of(topology, scope)) is not None])


async def rooms_with_unnamed(
    bindings: BindingStore, topology: TopologySource, rooms: Collection[Scope],
) -> frozenset[Scope]:
    """Those of `rooms` whose own member list, or their server's, holds somebody who is nobody
    Nora knows, or was never counted."""
    marks = await bindings.member_list_marks()
    closed = set()
    for mark in marks:
        if mark.unnamed == 0:
            continue
        # Read since for another scope, one source's list says of the same room who is on it now.
        newer = [later for later in marks if later.unnamed == 0
                 and (later.service, later.collection) == (mark.service, mark.collection)
                 and later.observed_ms > mark.observed_ms]
        for room in rooms:
            if await _lists(topology, mark, room, unplaced=True) and not any(
                    [await _lists(topology, later, room, unplaced=False) for later in newer]):
                closed.add(room)
    return frozenset(closed)


async def server_lists(
    bindings: BindingStore, topology: TopologySource, rooms: Collection[Scope],
) -> dict[Scope, frozenset[Scope]]:
    """Where the list of each channel's server is kept: under the one channel it was read for, or
    under the server. A room of no server is left out."""
    marks = await bindings.member_list_marks()
    found = {}
    for room in rooms:
        server = room.id.rpartition("/")[0].partition("/")[2]
        held = [mark.scope for mark in marks if server and mark.collection == server
                and await _lists(topology, mark, room, unplaced=False)]
        if held:
            found[room] = frozenset(held)
    return found


async def _lists(
    topology: TopologySource, mark: SourceObservation, room: Scope, *, unplaced: bool,
) -> bool:
    platform, _, chat = room.id.partition("/")
    here = unplaced if mark.platform is None else mark.platform == platform
    if here and mark.collection in (chat, chat.partition("/")[0]):
        return True  # It was read of this room or of its server, wherever it lets people in.
    if mark.scope.kind is ScopeKind.SPACE:
        return room.id.startswith(f"{mark.scope.id}/")
    if mark.scope.kind is not ScopeKind.ROOM:
        return False
    try:
        return mark.scope == room or (
            await topology.address_of(mark.scope) == await topology.address_of(room))
    except Exception:  # noqa: BLE001 - it may be this room: the caller says what that means
        return unplaced


async def on_any_list(bindings: BindingStore, topology: TopologySource, canonical: str) -> bool:
    """Whether there is one: a list that cannot be placed matters only where no other can."""
    unread: Exception | None = None
    for scope in await _current(bindings, topology, canonical):
        try:
            if await _unit_of(topology, scope) is not None:
                return True
        except Exception as exc:  # noqa: BLE001 — raised below unless another list decides
            unread = exc
    if unread is not None:
        raise unread
    return False
