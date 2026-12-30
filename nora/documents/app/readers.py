"""Who a document is read for. Clearance says what they may know; the lists of people are read here,
anew for each answer. Two things are a document's own and close more: only those its room names read
it, and in a room that names nobody only who asked for it. One is how Clearance is asked: a document
stays with its room, so on a page of one's own its room is the place it is read in, as a private
chat is, and what could not be placed is still open to the people of that room."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from nora.access import IdentityAccess
from nora.agent.clearance import Readers, is_private
from nora.agent.lineage import LineagePolicy
from nora.domain.access_contract import Action
from nora.domain.clearance import Clearance, for_nobody, for_oneself
from nora.domain.documents import (
    DocumentAuthority,
    DocumentReader,
    DocumentSummary,
    DocumentsUnreadError,
    RoomKey,
)
from nora.domain.lineage import PORTAL, LiveRoom, RenderRoom, RoomFacts, room_key, split_room
from nora.domain.managed import Verdict

#: Who is in a room now, or None where nobody can look.
WhoIsThere = Callable[[str, str], Awaitable[LiveRoom | None]]


async def _nobody_looked(_platform: str, _conversation_id: str) -> LiveRoom | None:
    return None


@dataclass(frozen=True, slots=True)
class _Room:
    """A room of one unit with the lists of people it is judged by."""

    facts: RoomFacts
    target: RenderRoom

    @property
    def keys(self) -> frozenset[RoomKey]:
        return frozenset((self.facts.platform, address) for address in self.facts.ids)

    @property
    def people(self) -> frozenset[str]:
        """Whom it names; somebody unknown on its list takes nothing from them."""
        facts = self.facts
        named = facts.present if facts.persons is None and facts.unnamed else facts.persons
        return frozenset(self.target.canonical(person) for person in named or ())

    @property
    def unread(self) -> bool:
        """Whether its people may be missing only because they could not be read."""
        return (self.target.unknown_members and self.facts.persons is None
                and not self.facts.unnamed)

    @property
    def nameless(self) -> bool:
        """Whether it names nobody, which was read; a private chat is its holder's or nobody's."""
        return not self.people and not self.unread and not is_private(self.facts)

    def clearance(self, person: str, own: frozenset[str] = frozenset()) -> Clearance:
        """What `person` may be shown of the documents of this room, which is theirs to read. As
        in one's private chats, what could not be placed stays with the people of the room."""
        return for_oneself(self.target, person, own | self.facts.references)


class ClearedReaders:
    """`DocumentReaders` by Clearance."""

    def __init__(
        self, access: IdentityAccess, lineage: LineagePolicy, *,
        refresh: Callable[[], Awaitable[Any]] | None = None,
        who_is_there: WhoIsThere = _nobody_looked,
    ) -> None:
        self._access = access
        self._people = Readers(access, lineage)
        self._refresh = refresh
        #: Set once the platforms can tell it. Until then a room shows only what is its own.
        self.who_is_there = who_is_there

    async def _readers(self) -> Readers:
        """Asked by the rooms of now, which another process may have moved or taken away."""
        if self._refresh is not None:
            await self._refresh()
        return self._people

    async def oneself(self, person_id: str) -> DocumentReader:
        lineage = (await self._readers()).lineage
        chat = lineage.portal_room(person_id)
        units = sorted({room.unit for room in lineage.rooms} | (
            {chat.unit} if chat is not None else set()))
        return _together([await self._in_unit(person_id, unit) for unit in units])

    async def _in_unit(self, person_id: str, unit: str) -> DocumentReader:
        target, cleared = await self._people.clearance_of(person_id, unit)
        person = cleared.oneself
        if person is None:  # Suspended, or nobody Nora knows.
            return DocumentReader(unread=cleared.unread)
        if self._rooms_missing(unit):
            raise DocumentsUnreadError
        own, chat = cleared.here, self._people.lineage.portal_room(person)
        places: dict[RoomKey, Clearance] = {
            (platform, address): cleared for platform, address in map(split_room, own)
            if platform is not None}
        kept, asked, unread = set[RoomKey](), set[RoomKey](places), target.unknown_members
        if chat is not None and chat.unit == unit and not own:
            asked |= {(chat.platform, address) for address in chat.ids}
            unread |= cleared.unread
        for facts in target.rooms:
            if facts.unit != unit or facts.platform == PORTAL:
                continue
            room = _Room(facts, target)
            asked |= room.keys
            if person in room.people:
                pass
            elif room.nameless and await self._still_uses(person, facts):
                kept |= room.keys
            else:
                continue
            places |= dict.fromkeys(room.keys, room.clearance(person, own))
        return DocumentReader(
            places, frozenset(kept), self._ids(person_id, person, target), frozenset(asked), unread)

    async def in_room(
        self, platform: str, conversation_id: str, asker: str | DocumentAuthority | None,
    ) -> DocumentReader:
        if asker is None:
            return DocumentReader()
        if isinstance(asker, DocumentAuthority) and asker.alone:
            return await self._thinking(platform, conversation_id, asker)
        live = await self.who_is_there(platform, conversation_id)
        target, cleared = await (await self._readers()).clearance_for(
            platform, conversation_id, live)
        if target.room is None:
            return DocumentReader()
        room = _Room(target.room, target)
        unread = (target.unknown_members or live is None or not live.available or live.degraded
                  or not (live.person_ids or live.unnamed)
                  or self._rooms_missing(target.room.unit))
        closed = DocumentReader(asked=room.keys, unread=unread)
        if isinstance(asker, DocumentAuthority):
            if not (room.people and room.keys & asker.rooms and asker.unit == room.facts.unit):
                return closed
            return DocumentReader(
                dict.fromkeys(room.keys, cleared), asked=room.keys, unread=unread)
        person = target.canonical(await self._access.canonical_person(asker) or asker)
        if person not in room.people and not (
                room.nameless and await self._still_uses(person, room.facts)):
            return closed
        return DocumentReader(
            dict.fromkeys(room.keys, cleared), room.keys if room.nameless else frozenset(),
            self._ids(asker, person, target), room.keys, unread)

    async def _thinking(
        self, platform: str, conversation_id: str, asker: DocumentAuthority,
    ) -> DocumentReader:
        """For Nora alone: over a unit's groups, or one private chat as its holder may read."""
        readers = await self._readers()
        if asker.chat is not None:
            holder = await self._access.direct_holder(*asker.chat)
            found = (DocumentReader() if holder is None
                     else await self._in_unit(holder, asker.unit))
            if holder is not None and asker.chat[0] != PORTAL:
                # A listed private chat on another platform; its holder is the one who is there.
                target, cleared = await readers.clearance_for(
                    *asker.chat, LiveRoom(frozenset({holder}), recorded=True))
                if target.room is not None and holder in _Room(target.room, target).people:
                    keys = _Room(target.room, target).keys
                    found = _together((found, DocumentReader(
                        dict.fromkeys(keys, cleared), asked=keys, unread=target.unknown_members)))
        else:
            target = await readers.lineage.read_unit(asker.unit)
            groups = [_Room(facts, target) for facts in target.rooms
                      if facts.unit == asker.unit and not is_private(facts)]
            cleared = for_nobody(frozenset().union(*(room.facts.references for room in groups)))
            found = DocumentReader(
                {key: cleared for room in groups if room.people for key in room.keys},
                asked=frozenset().union(*(room.keys for room in groups)),
                unread=target.unknown_members or self._rooms_missing(asker.unit))
        here = frozenset({(platform, conversation_id)}) & asker.rooms
        return DocumentReader(
            {key: held for key, held in found.places.items() if key in asker.rooms} if here else {},
            found.kept, found.makers, found.asked & asker.rooms, found.unread)

    async def cleared(
        self, platform: str, conversation_id: str, asker: str | DocumentAuthority,
        summary: DocumentSummary | None, sources: Any,
    ) -> bool:
        target, _ = await (await self._readers()).clearance_for(platform, conversation_id, None)
        if target.room is None:
            return False
        room = _Room(target.room, target)
        if room.unread:
            raise DocumentsUnreadError
        if room.people:
            readers: Iterable[str] = room.people
        elif isinstance(asker, DocumentAuthority) or not room.nameless:
            return False  # Nothing is made unasked in a room that names nobody.
        else:
            asked_by = summary.created_by if summary is not None else asker
            readers = {target.canonical(await self._access.canonical_person(asked_by) or asked_by)}
        origin, unread = room_key(platform, conversation_id), False
        missing = self._rooms_missing(target.room.unit)
        for person in readers:
            held = room.clearance(person)
            if held.permits(sources, origin=origin, source="document_revision"):
                continue
            if summary is not None and not all(
                    held.permits(before, origin=origin, source="document_revision")
                    for before in summary.sources):
                continue  # They may not read it now either.
            if not (held.unread or missing):
                return False
            unread = True
        if unread:
            raise DocumentsUnreadError
        return True

    def _rooms_missing(self, unit: str) -> bool:
        """Whether a server of the unit cannot be listed now: its rooms are missing, not gone."""
        return any(room.endswith("/") for room in self._people.lineage.unsettled(unit))

    def _ids(self, asked_as: str, person: str, target: RenderRoom) -> frozenset[str]:
        """Every id one person had, for what was asked for under it."""
        return frozenset({asked_as, person, *self._access.former_ids_for(person)}) | {
            old for old, now in target.aliases.items() if now == person}

    async def _still_uses(self, person: str, facts: RoomFacts) -> bool:
        """Whether they may still use a room that names nobody; raises when nobody could tell."""
        # They may look at one that anyone may look at, and speak where nobody is named.
        verdict = (await self._access.permitted(
            platform=facts.platform, conversation_id=facts.primary_id or min(facts.ids),
            person_id=person, permit=Action.VIEW if facts.persons is None else Action.SPEAK,
        )).verdict
        if verdict is Verdict.UNAVAILABLE:
            raise DocumentsUnreadError
        return verdict is Verdict.ALLOWED


def _together(readers: Iterable[DocumentReader]) -> DocumentReader:
    """One person's documents over all their units, which share no room."""
    places: dict[RoomKey, Clearance] = {}
    kept, makers, asked, unread = set[RoomKey](), set[str](), set[RoomKey](), False
    for reader in readers:
        places |= reader.places
        kept |= reader.kept
        makers |= reader.makers
        asked |= reader.asked
        unread |= reader.unread
    return DocumentReader(places, frozenset(kept), frozenset(makers), frozenset(asked), unread)
