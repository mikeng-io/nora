"""The member lists a managed person is on now, each in a unit the settings still name. A room
that cannot be placed now raises: it is not absent."""

from __future__ import annotations

from nora.domain.managed import MembershipState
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
