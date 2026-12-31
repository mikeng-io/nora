"""Who the readers of an answer are, and the clearance they are given.
What they may know is decided in `nora.domain.clearance`; here only the lists it needs are read.
Somebody's web chat is the one private chat with Nora that is held in a unit: every other private
message is refused before it is recorded, and a listed room that is one is no group here."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy, links_in
from nora.agent.room import Room
from nora.domain.clearance import Clearance, for_oneself, for_room
from nora.domain.lineage import PORTAL, LiveRoom, RenderRoom, RoomFacts
from nora.domain.managed import Verdict
from nora.domain.management import Scope, ScopeKind
from nora.persons import names_private_chat


def is_private(room: RoomFacts) -> bool:
    """Whether a room is somebody's private chat, which its address alone says."""
    return any(names_private_chat(room.platform, address) for address in room.ids)


class Readers:
    """Gives the readers in one place their clearance, asked anew for each answer."""

    def __init__(self, access: IdentityAccess, lineage: LineagePolicy) -> None:
        self._access = access
        self.lineage = replace(lineage, mode="on", _access=access)

    async def clearance_for(
        self, platform: str, conversation_id: str, live: LiveRoom | None,
    ) -> tuple[RenderRoom, Clearance]:
        """The place with its unit's rooms, and what who is there may be shown."""
        target = await self.lineage.read_room(
            platform=platform, conversation_id=conversation_id, live=live)
        target = replace(target, rooms=tuple(r for r in target.rooms if not is_private(r)))
        if target.room is None or target.room.platform != PORTAL:
            return target, for_room(target)
        return await self._own(target, target.room)

    async def clearance_of(self, person: str, unit: str) -> tuple[RenderRoom, Clearance]:
        """What one person may be shown of `unit` on a page they alone look at: what their
        private chat with Nora may show them, where that is held in this unit."""
        target = await self.lineage.read_unit(unit)
        target = replace(target, rooms=tuple(r for r in target.rooms if not is_private(r)))
        holder = await self._access.direct_holder(PORTAL, person)
        if holder is None:  # Suspended, or nobody Nora knows.
            target = replace(target, room=None, rooms=())
            return target, for_room(target)
        chat, own, unread = self.lineage.portal_room(holder), frozenset[str](), False
        if chat is not None and chat.unit == unit:
            may = await self._access.check(
                scope=Scope(ScopeKind.UNIT, unit), person_id=holder, permit="direct")
            unread = may.verdict not in (Verdict.ALLOWED, Verdict.DENIED)
            if may.verdict is Verdict.ALLOWED:
                former = {old for old, now in target.aliases.items() if now == holder}
                own = replace(chat, ids=chat.ids | former | frozenset(
                    self._access.former_ids_for(holder))).references
        clearance = for_oneself(target, holder, own)
        return target, replace(clearance, told=frozenset(), unread=clearance.unread or unread)

    async def _own(self, target: RenderRoom, here: RoomFacts) -> tuple[RenderRoom, Clearance]:
        """A web chat, which is its holder's under every id they had."""
        # Nobody holds it while they may not use it.
        holder = (await self._access.direct_holder(PORTAL, here.primary_id)
                  if here.persons else None)
        if holder is None:
            target = replace(target, room=replace(here, persons=None), rooms=())
            return target, for_room(target)
        chat = self.lineage.portal_room(holder) or here
        # As this read found them, for what the process keeps may be older; a file has only that.
        former = {old for old, now in target.aliases.items() if now == holder}
        chat = replace(chat, persons=frozenset({holder}), ids=here.ids | chat.ids | former
                       | frozenset(self._access.former_ids_for(holder)))
        here = replace(here, ids=chat.ids, persons=chat.persons)
        target = replace(target, room=here, rooms=(*target.rooms, chat))
        if _joined(target.live, holder):
            return target, for_room(target)
        return target, for_oneself(target, holder, here.references)


def closed_lines(
    access: IdentityAccess, lineage: LineagePolicy, room_for: Callable[[str, str], Room],
) -> Callable[[str, str], Awaitable[frozenset[int]]]:
    """Which lines of a room's own talk were said of somebody there before they joined, by
    platform and room. Who is there is asked only in a unit where Nora has connected somebody. It
    raises when the links cannot be read, for then any line may be one."""
    readers = Readers(access, lineage)

    async def closed(platform: str, conversation_id: str) -> frozenset[int]:
        unit = readers.lineage.unit_of(platform, conversation_id)
        if platform == PORTAL or unit is None or await links_in(access, unit) == ():
            return frozenset()  # A web chat's lines are its holder's own.
        live = (await room_for(platform, conversation_id).scope()).live()
        _, clearance = await readers.clearance_for(platform, conversation_id, live)
        return clearance.before.closed_lines()

    return closed


def _joined(live: LiveRoom | None, holder: str) -> bool:
    """Whether somebody beside its holder is in a private chat, whose list may leave them out."""
    if live is None:
        return False
    return bool(live.person_ids - {holder}) or live.unnamed > (holder not in live.person_ids)
