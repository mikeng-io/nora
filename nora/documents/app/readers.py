"""Who a document is read for. Clearance says what they may know; the lists of people are read here,
anew for each answer. Two things are a document's own and close more: only those its room names read
it, and in a room that names nobody only who asked for it. On a page of one's own the document's
room is the place it is read in (docs/design/documents/lifecycle.md)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any

from nora.access import IdentityAccess
from nora.agent.clearance import Readers, is_private
from nora.agent.lineage import LineagePolicy
from nora.domain.access_contract import Action
from nora.domain.clearance import Clearance, for_nobody, for_oneself, for_room
from nora.domain.documents import (
    DocumentAuthority,
    DocumentReader,
    DocumentReaders,
    DocumentSummary,
    DocumentsUnreadError,
    RoomKey,
    open_to,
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


def _had_it_been_read(target: RenderRoom, person: str) -> RenderRoom:
    """`target` at its most open: what is closed even so is closed whatever those lists say."""
    here, live = target.room, target.live
    rooms = target.rooms + ((here,) if here is not None else ())
    # An unread list names everybody; nobody but `person` is in the room itself.
    everybody = frozenset({person}).union(
        *target.circles, *(room.persons or room.present or () for room in rooms))

    def read(facts: RoomFacts, persons: frozenset[str]) -> RoomFacts:
        return replace(facts, persons=persons, present=everybody) if (
            _Room(facts, target).unread) else facts

    if live is None or not live.available or live.degraded or not (
            live.person_ids or live.unnamed):
        live = LiveRoom(frozenset({person}), recorded=True)
    return replace(
        target, rooms=tuple(read(facts, everybody) for facts in target.rooms), live=live,
        room=read(here, frozenset({person})) if here is not None else None, unknown_members=False)


def _might(target: RenderRoom, cleared: Clearance, person: str) -> Clearance:
    """What `cleared`, given for the place of `target`, would be had every list been read."""
    read = _had_it_been_read(target, person)
    return for_room(read) if cleared.oneself is None else for_oneself(
        read, cleared.oneself, cleared.here)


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

    async def oneself(self, person_id: str, *, outside: bool = False) -> DocumentReader:
        lineage = (await self._readers()).lineage
        chat = lineage.portal_room(person_id)
        units = sorted({room.unit for room in lineage.rooms} | (
            {chat.unit} if chat is not None else set()))
        if lineage.unlisted_units():
            raise DocumentsUnreadError
        held = [await self._in_unit(person_id, unit, outside=outside) for unit in units]
        if lineage.unlisted_units():  # A listing may have run out meanwhile.
            raise DocumentsUnreadError
        return _together(held)

    async def _in_unit(
        self, person_id: str, unit: str, *, outside: bool = False,
    ) -> DocumentReader:
        target, cleared = await self._people.clearance_of(person_id, unit)
        person = cleared.oneself
        if person is None:  # Suspended, or nobody Nora knows.
            return DocumentReader()
        own, chat = cleared.here, self._people.lineage.portal_room(person)
        places: dict[RoomKey, Clearance] = {
            (platform, address): cleared for platform, address in map(split_room, own)
            if platform is not None}
        kept, might, read = set[RoomKey](), dict[RoomKey, Clearance](), _had_it_been_read(
            target, person)
        # Whether they may use their private chat could not be asked.
        mine = own or (chat.references if chat is not None and chat.unit == unit
                       and cleared.unread else frozenset())
        might |= {(platform, address): for_oneself(read, person, mine)
                  for platform, address in map(split_room, mine) if platform is not None}
        rooms = [(_Room(facts, target), once_read)
                 for facts, once_read in zip(target.rooms, read.rooms, strict=True)
                 if facts.unit == unit and facts.platform != PORTAL]
        used = await self._still_uses(person, [room for room, _ in rooms if room.nameless])
        for room, once_read in rooms:
            named = person in room.people
            if not (named or room.unread or room.keys <= used):
                continue
            might |= dict.fromkeys(room.keys, _Room(once_read, read).clearance(person, mine))
            if not room.unread:
                places |= dict.fromkeys(room.keys, room.clearance(person, own))
                kept |= frozenset() if named else room.keys
        if outside:
            private = {key for room, _ in rooms if is_private(room.facts) for key in room.keys} | {
                (platform, address) for platform, address in map(split_room, own | mine)}
            places, might = ({key: held.for_outside(own | mine) for key, held in found.items()
                              if key not in private} for found in (places, might))
        return DocumentReader(
            places, frozenset(kept), self._ids(person_id, person, target), might)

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
        if isinstance(asker, DocumentAuthority):
            if not (room.keys & asker.rooms and asker.unit == room.facts.unit):
                return DocumentReader()
            if room.unread:
                raise DocumentsUnreadError
            return self._here(room, cleared, min(room.people)) if room.people else DocumentReader()
        person = target.canonical(await self._access.canonical_person(asker) or asker)
        found = self._here(room, cleared, person)
        if room.unread:
            return replace(found, places={})
        if person not in room.people and not (
                room.nameless and await self._still_uses(person, [room])):
            return DocumentReader()
        return replace(found, kept=room.keys if room.nameless else frozenset(),
                       makers=self._ids(asker, person, target))

    @staticmethod
    def _here(room: _Room, cleared: Clearance, person: str) -> DocumentReader:
        return DocumentReader(
            dict.fromkeys(room.keys, cleared),
            might=dict.fromkeys(room.keys, _might(room.target, cleared, person)))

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
                    found = _together((
                        found, self._here(_Room(target.room, target), cleared, holder)))
        else:
            target = await readers.lineage.read_unit(asker.unit)
            groups = [_Room(facts, target) for facts in target.rooms
                      if facts.unit == asker.unit and not is_private(facts)]
            cleared = for_nobody(frozenset().union(*(room.facts.references for room in groups)))
            found = DocumentReader(
                {key: cleared for room in groups if room.people for key in room.keys},
                might={key: cleared for room in groups if room.people or room.unread
                       for key in room.keys})
        here = frozenset({(platform, conversation_id)}) & asker.rooms
        its = asker.rooms if here else frozenset()
        return replace(
            found, places={key: held for key, held in found.places.items() if key in its},
            might={key: held for key, held in found.might.items() if key in its})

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
        for person in readers:
            held = room.clearance(person)
            might = _Room(target.room, _had_it_been_read(target, person)).clearance(person)
            knows = open_to(held, might, (sources,), origin=origin)
            if knows or (summary is not None and open_to(
                    held, might, summary.sources, origin=origin) is False):
                continue  # They may know it, or may not read what is there now either.
            if knows is None or (summary is not None and open_to(
                    held, might, summary.sources, origin=origin) is None):
                unread = True
            else:
                return False
        if unread:
            raise DocumentsUnreadError
        return True

    def _ids(self, asked_as: str, person: str, target: RenderRoom) -> frozenset[str]:
        """Every id one person had, for what was asked for under it."""
        return frozenset({asked_as, person, *self._access.former_ids_for(person)}) | {
            old for old, now in target.aliases.items() if now == person}

    async def _still_uses(self, person: str, rooms: Iterable[_Room]) -> frozenset[RoomKey]:
        """Those of these rooms that name nobody and they may still use; raises when unread."""
        if not (rooms := tuple(rooms)):
            return frozenset()
        # They may look at one that anyone may look at, and speak where nobody is named.
        answers = await self._access.permitted_each([
            (room.facts.platform, room.facts.primary_id or min(room.facts.ids),
             Action.VIEW if room.facts.persons is None else Action.SPEAK)
            for room in rooms], person_id=person)
        if any(answer.verdict is Verdict.UNAVAILABLE for answer in answers):
            raise DocumentsUnreadError
        return frozenset[RoomKey]().union(*(
            room.keys for room, answer in zip(rooms, answers, strict=True)
            if answer.verdict is Verdict.ALLOWED))


class OutsideReaders:
    """`DocumentReaders` for an MCP client of a person: nothing of a private chat, or made from
    what may not leave Nora."""

    def __init__(self, readers: DocumentReaders) -> None:
        self._readers = readers

    async def oneself(self, person_id: str, *, outside: bool = True) -> DocumentReader:
        return await self._readers.oneself(person_id, outside=True)

    async def in_room(
        self, platform: str, conversation_id: str, asker: str | DocumentAuthority | None,
    ) -> DocumentReader:
        return DocumentReader()  # It is in no room.

    async def cleared(
        self, platform: str, conversation_id: str, asker: str | DocumentAuthority,
        summary: DocumentSummary | None, sources: Any,
    ) -> bool:
        return await self._readers.cleared(platform, conversation_id, asker, summary, sources)


def _together(readers: Iterable[DocumentReader]) -> DocumentReader:
    """One person's documents over all their units, which share no room."""
    readers = tuple(readers)
    return DocumentReader(
        {key: held for reader in readers for key, held in reader.places.items()},
        frozenset[RoomKey]().union(*(reader.kept for reader in readers)),
        frozenset[str]().union(*(reader.makers for reader in readers)),
        {key: held for reader in readers for key, held in reader.might.items()})
