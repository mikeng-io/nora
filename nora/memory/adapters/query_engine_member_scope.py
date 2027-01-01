"""What one signed-in person may be shown of one unit, settled before a member read opens."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from types import MappingProxyType
from typing import Protocol

from nora.access import IdentityAccess
from nora.domain.clearance import Clearance
from nora.domain.lineage import RoomFacts, room_key
from nora.domain.managed import CheckResult
from nora.memory.domain.member_scope import MemberScope
from nora.memory.domain.retrieval import RetrievalUnavailableError


class MemberScopeSnapshot(Protocol):
    """One viewer's managed access, as `viewer_scopes` answers it."""

    @property
    def units(self) -> frozenset[str]: ...

    @property
    def rooms(self) -> frozenset[tuple[str, str]]: ...

    @property
    def direct_units(self) -> frozenset[str]: ...

    @property
    def room_units(self) -> Mapping[tuple[str, str], str]: ...


MemberAccess = Callable[[str], Awaitable[MemberScopeSnapshot | CheckResult]]


class PageAccess(Protocol):
    """What one person may be shown of a unit, and every room known in it."""

    access: IdentityAccess

    async def of_oneself(self, unit: str, person: str) -> Clearance: ...

    async def unit_room_index(
        self, unit: str,
    ) -> tuple[tuple[RoomFacts, ...], dict[str, str], frozenset[str]]: ...


async def member_scope(
    viewer_access: MemberAccess, pages: PageAccess, unit: str, viewer: str, *,
    outside: bool = False,
) -> tuple[MemberScope, MemberScopeSnapshot]:
    """Mint the member's scope in `unit` before any snapshot opens; what is unread of it makes it
    unavailable. The answer of managed access is asked first: whoever compares it afterwards then
    learns of a change between the two."""
    try:
        snapshot = await viewer_access(viewer)
        presented = await pages.access.presented_by(viewer)
        if isinstance(snapshot, CheckResult) or presented is None:
            raise RetrievalUnavailableError("member_access_unavailable")
        _, keys, private = await pages.unit_room_index(unit)
    except RetrievalUnavailableError:
        raise
    except Exception as exc:
        raise RetrievalUnavailableError("member_access_unavailable") from exc
    clearance = await pages.of_oneself(unit, viewer)
    if outside:
        clearance = clearance.for_outside()
    known = {ref: key for ref, key in keys.items() if ref not in private}
    return MemberScope(
        unit=unit, viewer_ids=frozenset((viewer, *presented[0])), clearance=clearance,
        known=MappingProxyType(known), outside=outside,
        viewed=frozenset(
            key for (platform, ref), owner in snapshot.room_units.items()
            if owner == unit and (key := known.get(room_key(platform, ref))) is not None),
    ), snapshot
