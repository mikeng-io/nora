"""Whose page a member read is for, and how the unit's rooms are named on it. What the person may
be shown is their `clearance` (cognition/query-engine.md «Authority»); nothing here decides it."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from nora.domain.clearance import Clearance
from nora.domain.identity import room_handle
from nora.domain.lineage import room_key


@dataclass(frozen=True, slots=True)
class MemberScope:
    """One signed-in person in one unit, minted from managed access by code."""

    unit: str
    #: The person's identity and each retired id now an alias of it.
    viewer_ids: frozenset[str]
    #: What their own private chat with Nora may show them.
    clearance: Clearance
    #: Each reference that names one shared room of the unit, with that room's key.
    known: Mapping[str, str] = field(default_factory=dict)
    #: Keys of the shared rooms they may view now, which may be named. It opens no record.
    viewed: frozenset[str] = frozenset()
    #: Whether what is read leaves Nora, to a model somebody else runs.
    outside: bool = False


def shared_room(
    scope: MemberScope, granted: Mapping[tuple[str, str], str], handle: str,
) -> str | None:
    """The key of the shared room `handle` names, among the rooms access `granted` the viewer in
    this unit; None for any other, a private chat included."""
    for (platform, ref), unit in granted.items():
        key = scope.known.get(room_key(platform, ref))
        if unit == scope.unit and key is not None and room_handle(key) == handle:
            return key
    return None


def room_refs(scope: MemberScope, key: str) -> tuple[str, ...]:
    """Every reference a record said in the room `key` may carry."""
    return tuple(sorted(ref for ref, found in scope.known.items() if found == key))
