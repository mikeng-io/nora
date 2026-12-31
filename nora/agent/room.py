"""Index only visible names so outsiders look unknown and membership stays private. Aliases may name
lookup targets but cannot authenticate senders because anyone can set a display name. Exclude self
to avoid counting Nora as an unnamed stranger."""

from __future__ import annotations

import logging
from collections.abc import Sequence, Set
from copy import copy
from dataclasses import dataclass, field
from typing import Any

from ..domain.documents import DocumentAuthority
from ..domain.lineage import PORTAL, LiveRoom
from ..domain.managed import room_scope_id
from ..domain.management import Scope, ScopeKind
from ..domain.models import PersonRef, TranscriptRow
from ..domain.ports import Roster, RosterSource
from ..persons import Persons

log = logging.getLogger("nora.agent.room")

# Keep the literal quote variants because replacing ambiguous characters would change which
# Cantonese names match.
_WRAPPERS = "「」『』《》〈〉“”‘’\"'()（）[]【】 \t　"  # noqa: RUF001


def _key(name: str) -> str:
    """The one normalisation both sides of a name match go through."""
    return " ".join(str(name).strip(_WRAPPERS).split()).casefold()


@dataclass(frozen=True)
class RoomView:
    """A degraded roster narrows scope to the tagger, distinct from an empty room. Count unnamed
    accounts without exposing phone numbers or ACIs."""

    available: bool
    people: tuple[PersonRef, ...] = ()
    unnamed: int = 0
    degraded: bool = False
    #: Every id of the unnamed accounts, for code alone; None where they were only counted.
    accounts: frozenset[str] | None = field(default=None, repr=False)

    def live(self) -> LiveRoom:
        """Who is here, as a clearance is asked with."""
        return LiveRoom(frozenset(p.person_id for p in self.people), self.unnamed,
                        self.available, self.degraded, accounts=self.accounts)

    def find(self, name: str) -> tuple[PersonRef, ...]:
        """Return all exact matches because guessing a shared nickname could attach memory to the
        wrong person."""
        return find_by_name(self.people, name)


def find_by_name(people, name: str) -> tuple[PersonRef, ...]:
    """Everyone of `people` who has that whole name. What acts on somebody asks this one."""
    wanted = _key(name)
    if not wanted:
        return ()
    return tuple(p for p in people if wanted in _names_of(p))


def who_is_meant(people: Sequence[PersonRef], name: str) -> tuple[PersonRef, ...]:
    """For a read: whoever has that whole name, or with nobody, whose name has its words in a row,
    as a first name. Give in one call all who may be meant and may be named to the reader."""
    if (whole := find_by_name(people, name)) or not (wanted := _key(name)):
        return whole
    return tuple(p for p in people if any(f" {wanted} " in f" {n} " for n in _names_of(p)))


def tell_apart(
    matches: Sequence[PersonRef], among: Sequence[PersonRef], *, by_id: bool,
) -> list[str | None]:
    """Find a full name or alias that resolves uniquely within the supplied population. With none,
    the person id only where `by_id`; a tag turn's model is never handed a person id."""
    out: list[str | None] = []
    for p in matches:
        full = " ".join(n for n in (p.first_name, p.last_name) if n)
        label = next(
            (c for c in (full, p.name, *p.aliases)
             if c and c != p.person_id and find_by_name(among, c) == (p,)),
            p.person_id if by_id else None,
        )
        out.append(label)
    return out


def _names_of(person: PersonRef) -> frozenset[str]:
    """Normalize aliases only within the caller's lookup scope."""
    full = " ".join(p for p in (person.first_name, person.last_name) if p)
    candidates = [person.name, person.first_name, person.last_name, full, *person.aliases]
    return frozenset(key for c in candidates if (key := _key(c)))


def trigger_message_ids(
    transcript: Sequence[TranscriptRow], *, sender_id: str, timestamp: int,
) -> tuple[int, ...]:
    """Match sender and timestamp in the prompt window. Cite nothing on a miss because guessing a
    nearby row would attribute the turn to the wrong message."""
    return tuple(
        r.id for r in transcript
        if not r.is_nora and r.sender_id == sender_id and r.ts == timestamp
    )


class Room:
    """Read the roster once per tag so repeated tools cost one daemon round trip. Refresh managed
    bindings and names on each lookup."""

    def __init__(
        self,
        *,
        platform: str,
        conversation_id: str,
        roster_source: RosterSource | None,
        persons: Persons | None = None,
        access: Any = None,
        tagger: PersonRef | None = None,
        self_ids: Set[str] = frozenset(),
        tagger_card_injected: bool = False,
        trigger_message_ids: tuple[int, ...] = (),
        document_grant: DocumentAuthority | None = None,
        document_index: Any = None,
    ) -> None:
        self.document_grant = document_grant
        self.document_index = document_index
        self._trigger_message_ids = tuple(trigger_message_ids)
        self._platform = platform
        self._conversation_id = conversation_id
        self._roster_source = roster_source
        self._access = access
        self._persons = (access.persons_view() if access is not None else persons)
        self._tagger = tagger
        self._self_ids = frozenset(self_ids)
        self._tagger_card_injected = tagger_card_injected
        self._view: RoomView | None = None
        self._roster: Roster | None = None

    async def look_again(self) -> Room:
        """The same room with who is in it now: one more look at its list, and nobody named yet."""
        room = copy(self)
        room._view, room._roster = None, await self._read()
        return room

    @property
    def accounts(self) -> frozenset[frozenset[str]] | None:
        """The accounts in the room as this object found them; None where they were not read. A
        list with nobody on it is one that could not be read."""
        roster = self._roster
        return frozenset(roster.readers) or None if roster and roster.available else None

    @property
    def platform(self) -> str:
        """Read by writers storing a conversation key, which is always the platform, conversation id
        and type together."""
        return self._platform

    @property
    def conversation_id(self) -> str:
        return self._conversation_id

    @property
    def room_scope(self) -> Scope:
        return Scope(ScopeKind.ROOM, room_scope_id(self._platform, self._conversation_id))

    @property
    def access(self) -> Any:
        """The selected identity reader, absent only for explicitly unwired rooms."""
        return self._access

    @property
    def trigger_message_ids(self) -> tuple[int, ...]:
        """Cite triggering messages so withdrawals can follow their edges. Keep room-only lineage
        when no triggering row is visible."""
        return self._trigger_message_ids

    @property
    def tagger(self) -> PersonRef | None:
        """Return the mapped sender or None so degraded scope never invents a person."""
        return self._tagger

    @property
    def self_ids(self) -> frozenset[str]:
        """Nora's own accounts here, so a mention of anyone else can be told apart."""
        return self._self_ids

    @property
    def tagger_card_injected(self) -> bool:
        """Whether `<peer_history>` for the tagger is ALREADY in the prompt.

        Carries whether the block LANDED, never whether it was configured, so
        it is derived from the assembled `TagContext`, not from config.
        """
        return self._tagger_card_injected

    @property
    def roster(self) -> Roster:
        """The roster `members()` read; unavailable before the first read."""
        return self._roster or Roster(available=False)

    async def members(self) -> RoomView:
        """The room as the platform reports it. `available=False` if it could not be read."""
        if self._roster is None:
            self._roster = await self._read()
        if self._view is None or (self._access is not None and not self._access.is_file_backend):
            self._view = await self._resolve(self._roster)
        return self._view

    async def find(self, view: RoomView, name: str) -> tuple[PersonRef, ...]:
        """Resolve names and handles only within the room view. Count a person matched several ways
        once."""
        bare = _key(name).removeprefix("@")
        owners: frozenset[str]
        if not bare:
            owners = frozenset()
        elif self._access is not None:
            owners = await self._access.instagram_username_owners(bare)
        else:
            owners = (self._persons.instagram_username_owners(bare)
                      if self._persons is not None else frozenset())
        found: dict[str, PersonRef] = {}
        for ref in (
            *view.find(name), *view.find(bare),
            *(p for p in view.people if p.person_id in owners),
        ):
            found.setdefault(ref.person_id, ref)
        return tuple(found.values()) or who_is_meant(view.people, bare)

    async def scope(self) -> RoomView:
        """Narrow an unreadable roster to the known tagger to prevent broader disclosure."""
        try:
            view = await self.members()
        except Exception:  # noqa: BLE001 - identity lookup failure withholds the scope
            return RoomView(available=False)
        if view.available:
            return view
        if self._tagger is None:
            return view
        return RoomView(available=True, people=(self._tagger,), degraded=True)

    async def _read(self) -> Roster:
        if self._platform == PORTAL:
            # Its people are its holder alone, resolved like any member: no roster is asked.
            return Roster(available=True, members=(frozenset({self._conversation_id}),))
        source = self._roster_source
        if source is None:
            # An unwired roster provides no evidence that a room is empty.
            return Roster(available=False)
        try:
            return await source.roster(conversation_id=self._conversation_id)
        except Exception:
            # `RosterSource.roster` is documented never to raise. A tool inside
            # a live turn must degrade, never propagate; the failure is logged
            # loudly because an implementation that raises violates its port.
            log.exception("roster source raised for %s", self._conversation_id)
            return Roster(available=False)

    async def _resolve_account(self, value: str) -> PersonRef | None:
        if self._access is not None:
            return await self._access.resolve_ref(
                self._platform, value,
                scope=Scope(ScopeKind.ROOM, room_scope_id(self._platform, self._conversation_id)))
        return (self._persons.resolve(self._platform, value)
                if self._persons is not None else None)

    async def _resolve(self, roster: Roster) -> RoomView:
        if not roster.available or (self._access is None and self._persons is None):
            return RoomView(available=False)
        people: dict[str, PersonRef] = {}
        unnamed, accounts = 0, set[str]()
        for account in roster.readers:
            if account & self._self_ids:
                continue                      # Nora is in the room; she is not a member of it
            ref = None
            for value in sorted(account):
                if (ref := await self._resolve_account(value)) is not None:
                    break
            if ref is None:
                unnamed += 1
                accounts |= account
                continue
            # Keyed by person_id: one human holding two accounts in the same
            # group is one person in the room, not two.
            names = (name for id_ in sorted(account) for name in roster.member_names.get(id_, ()))
            people[ref.person_id] = people.get(ref.person_id, ref).with_aliases(names)
        return RoomView(
            available=True,
            people=tuple(sorted(people.values(), key=lambda p: (p.name, p.person_id))),
            unnamed=unnamed, accounts=frozenset(accounts),
        )
