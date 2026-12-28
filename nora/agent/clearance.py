"""Who the readers of an answer are, and the clearance they are given.
What they may know is decided in `nora.domain.clearance`; here only the lists it needs are read."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.clearance import Clearance, for_oneself, for_room
from nora.domain.lineage import PORTAL, LiveRoom, RenderRoom, RoomFacts


class Readers:
    """Gives the readers in one place their clearance, asked anew for each answer."""

    def __init__(self, access: IdentityAccess, lineage: LineagePolicy) -> None:
        self._access = access
        self.lineage = replace(lineage, mode="on", _access=access)

    async def clear(
        self, platform: str, conversation_id: str, live: LiveRoom | None,
    ) -> tuple[RenderRoom, Clearance]:
        """The place with its unit's rooms, a private chat with its holder's own, and what who is
        there may be shown."""
        target = await self.lineage.read_room(
            platform=platform, conversation_id=conversation_id, live=live)
        here = target.room
        if here is None:
            return target, for_room(target)
        rooms = tuple(r for r in target.rooms if r.unit == here.unit and r.platform != PORTAL)
        direct = await self._access.direct_addresses_on({r.platform for r in rooms})
        # Its holder, or nobody while they may not use it: it is no less private then.
        chats = {
            r: held if r.ids & direct[r.platform] else None for r in rooms
            if (held := await self._access.direct_owner(r.platform, r.primary_id)) is not None}
        private = frozenset(ref for r in chats for ref in r.references)
        if here.platform != PORTAL and not here.references & private:
            return target, for_room(target, private)
        return await self._held(target, here, chats, private)

    async def _held(
        self, target: RenderRoom, here: RoomFacts, holders: Mapping[RoomFacts, str | None],
        private: frozenset[str],
    ) -> tuple[RenderRoom, Clearance]:
        """A private chat, with who holds each one: its member list may name nobody."""
        if here.platform != PORTAL:
            holder = next((who for r, who in holders.items() if r.references & here.references),
                          None)
        else:  # Without anybody its holder may not use it now.
            holder = (await self._access.canonical_person(here.primary_id)
                      if here.persons else None)
        rooms = tuple(
            replace(r, persons=frozenset({who} if (who := holders[r]) is not None else ()))
            if r in holders else r for r in target.rooms if r.platform != PORTAL)
        own = [r for r, who in holders.items() if who == holder]
        if holder is None:
            here = replace(here, persons=None)
            return (target := replace(target, room=here, rooms=rooms)), for_room(target, private)
        portal = self.lineage.portal_room(holder)
        if portal is not None and portal.unit == here.unit:
            portal = replace(
                portal, ids=portal.ids | frozenset(self._access.former_ids_for(holder)),
                persons=frozenset({holder}))
            own.append(portal)
            rooms, private = (*rooms, portal), private | portal.references
            if here.platform == PORTAL:
                here = replace(here, ids=here.ids | portal.ids)
        here = replace(here, persons=frozenset({holder}))
        target = replace(target, room=here, rooms=rooms)
        if _joined(target.live, holder):
            return target, for_room(target, private)
        return target, for_oneself(
            target, holder, here.references.union(*(r.references for r in own)), private)


def _joined(live: LiveRoom | None, holder: str) -> bool:
    """Whether somebody beside its holder is in a private chat."""
    # Its platform's list may not name the holder, or be unread: whose chat it is comes from its
    # address and never from there.
    if live is None:
        return False
    return bool(live.person_ids - {holder}) or live.unnamed > (holder not in live.person_ids)
