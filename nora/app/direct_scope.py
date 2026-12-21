"""Resolve a signed-in person's direct room: every declared conversation their accounts hold
with Nora, read through the same room index Nora's own direct-room read uses."""

from __future__ import annotations

import nora.memory as memory
from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.conversation import DirectScope
from nora.domain.lineage import room_key
from nora.domain.managed import Verdict
from nora.domain.managed_ports import BindingStore
from nora.domain.management import Scope, ScopeKind
from nora.policy import Conversation, Policy


class DirectScopeUnavailableError(LookupError):
    """The account map or the grant could not be read, or names two people for one room."""


async def _holder(
    access: IdentityAccess, bindings: BindingStore, platform: str, address: str,
) -> str | None:
    raw = await access.direct_holder(platform, address)
    if raw is None:
        return None
    return await bindings.canonical_person(raw) or raw


async def _admitted(access: IdentityAccess, room: Conversation, viewer: str) -> bool:
    room_verdict = await access.permitted(
        platform=room.platform, conversation_id=room.primary_id, person_id=viewer,
    )
    # The room's own list is not the grant: `direct` on its unit decides, as for the wake.
    direct_verdict = await access.check(
        scope=Scope(ScopeKind.UNIT, room.unit), person_id=viewer, permit="direct",
    )
    if Verdict.UNAVAILABLE in (room_verdict.verdict, direct_verdict.verdict):
        raise DirectScopeUnavailableError("direct room access could not be checked")
    return room_verdict.allowed and direct_verdict.allowed


async def direct_scope_for(
    viewer: str, *, policy: Policy, access: IdentityAccess, bindings: BindingStore,
) -> DirectScope | None:
    """The viewer's direct scope across all their accounts, or None when they hold none.
    Raises when any room's holder is ambiguous or access is unreadable."""
    addresses: dict[str, frozenset[str]] = {}
    mine: list[Conversation] = []
    for room in policy.rooms():
        if not room.primary_id:
            continue
        if room.platform not in addresses:
            addresses[room.platform] = await access.direct_addresses(room.platform)
        if not room.ids & addresses[room.platform]:
            continue
        holders = {await _holder(access, bindings, room.platform, id_) for id_ in room.ids}
        holders.discard(None)
        if viewer not in holders:
            continue
        if holders != {viewer}:
            raise DirectScopeUnavailableError("a direct room names two people")
        if await _admitted(access, room, viewer):
            mine.append(room)
    if not mine:
        return None
    units = {room.unit for room in mine}
    if len(units) != 1:
        raise DirectScopeUnavailableError("a person's direct rooms span units")
    unit = units.pop()
    index = memory.wire.RetrievalAccess(access, LineagePolicy.from_policy(policy, access=access))
    _, keys, direct = await index.unit_room_index(unit)
    own = {room_key(room.platform, room.primary_id) for room in mine}
    aliases = frozenset(ref for ref in direct if keys[ref] in own)
    # An id the unit's index drops as ambiguous would hide its lines from the read: refuse.
    if any({id_, room_key(room.platform, id_)} - aliases for room in mine for id_ in room.ids):
        raise DirectScopeUnavailableError("a direct room's id names another room too")
    return DirectScope(
        unit=unit,
        rooms=tuple(sorted({(room.platform, id_) for room in mine for id_ in room.ids})),
        aliases=aliases,
    )
