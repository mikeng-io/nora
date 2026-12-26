"""What the Signal bridge can say of its account and groups, asked of signal-cli each time."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from nora.platform.bridge.contract import (
    NoSuchThingError,
    OwnAccountItem,
    PlatformActivityItem,
    PlatformActivityQuery,
    PlatformMemberItem,
    PlatformMembersQuery,
    PlatformRoomItem,
    PlatformRoomsQuery,
)
from nora.platform.signal.directory import ids_of

log = logging.getLogger("nora.signal.bridge_reads")

_FORMS = ("number", "uuid", "username")
Rpc = Callable[[str, dict[str, Any]], Awaitable[Any]]


def _member(record: object) -> PlatformMemberItem | None:
    """A member as signal-cli records one, None when it says something else."""
    if not isinstance(record, dict) or not ids_of(record) or any(
            not isinstance(record.get(form), str | None) for form in _FORMS):
        return None
    ids = ids_of(record)
    return PlatformMemberItem(
        id=str(record.get("uuid") or record.get("number") or record["username"]),
        name=None, accounts=sorted(ids))


class SignalReads:
    """`BridgeReads` over signal-cli."""

    def __init__(self, rpc: Rpc, *, account: str) -> None:
        self._rpc, self._account = rpc, account

    async def _ask(self, method: str) -> Any:
        """None when the daemon does not answer."""
        try:
            return await self._rpc(method, {}) or ()
        except Exception as exc:  # noqa: BLE001 — a read that failed is unavailable, whatever broke
            log.warning("signal read %s failed: %s", method, type(exc).__name__)
            return None

    async def reached(self) -> bool:
        """Whether the daemon answers for the account."""
        return await self._ask("getUserStatus") is not None

    async def own_accounts(self) -> Sequence[OwnAccountItem] | None:
        if not await self.reached():
            return None
        return [OwnAccountItem(id=self._account, name=None, accounts=[self._account])]

    async def _group(self, query: PlatformRoomsQuery | PlatformMembersQuery) -> Any:
        if query.within is not None:
            raise NoSuchThingError("Signal has no servers")
        groups = await self._ask("listGroups")
        if groups is None:
            return None
        for group in groups:
            if query.room in (group.get("id"), group.get("groupId")):
                return group
        raise NoSuchThingError("no such group")

    async def rooms(self, query: PlatformRoomsQuery) -> Sequence[PlatformRoomItem] | None:
        group = await self._group(query)
        return None if group is None else [
            PlatformRoomItem(id=str(query.room), name=group.get("name") or None)]

    async def members(self, query: PlatformMembersQuery) -> Sequence[PlatformMemberItem] | None:
        group = await self._group(query)
        if group is None:
            return None
        told = [_member(record) for record in group.get("members") or ()]
        known = [member for member in told if member is not None]
        return known if len(known) == len(told) else None

    async def activity(self, query: PlatformActivityQuery) -> Sequence[PlatformActivityItem] | None:
        return None
