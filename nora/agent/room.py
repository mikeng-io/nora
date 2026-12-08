"""Resolve room-scoped people within the room before looking up names.
`whereis` adds the sharing circle; an unreadable roster narrows lookup to the tagger.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence, Set
from dataclasses import dataclass
from typing import Any

from ..domain.managed import room_scope_id
from ..domain.management import Scope, ScopeKind
from ..domain.models import PersonRef, TranscriptRow
from ..domain.ports import Roster, RosterSource
from ..persons import Persons

log = logging.getLogger("nora.agent.room")

# Punctuation a name may arrive wrapped in when the model lifts it out of a Cantonese message —
# 「阿豹」 is how the name appears in the transcript.
_WRAPPERS = "「」『』《》〈〉“”‘’\"'()（）[]【】 \t　"  # noqa: RUF001


def _key(name: str) -> str:
    """The one normalisation both sides of a name match go through."""
    return str(name).strip(_WRAPPERS).strip().casefold()


@dataclass(frozen=True)
class RoomView:
    """Who is in this conversation, as far as Nora can tell right now.

    """

    available: bool
    people: tuple[PersonRef, ...] = ()
    unnamed: int = 0
    degraded: bool = False

    def find(self, name: str) -> tuple[PersonRef, ...]:
        """Every person IN THIS ROOM that `name` could mean.

        """
        return find_by_name(self.people, name)


def find_by_name(people, name: str) -> tuple[PersonRef, ...]:
    """Every person in `people` that `name` could mean.

    """
    wanted = _key(name)
    if not wanted:
        return ()
    return tuple(p for p in people if wanted in _names_of(p))


def tell_apart(
    matches: Sequence[PersonRef], among: Sequence[PersonRef], *, by_id: bool,
) -> list[str | None]:
    """What to call each of `matches` so that naming it again resolves to it alone among
        `among`: the first of its full name and its aliases that `find_by_name` resolves to
        exactly that person.
    """
    out: list[str | None] = []
    for p in matches:
        full = " ".join(n for n in (p.first_name, p.last_name) if n)
        label = next(
            (c for c in (full, *p.aliases) if c and find_by_name(among, c) == (p,)),
            p.person_id if by_id else None,
        )
        out.append(label)
    return out


def _names_of(person: PersonRef) -> frozenset[str]:
    """Every string this person may be called by, normalised.

    """
    full = " ".join(p for p in (person.first_name, person.last_name) if p)
    candidates = [person.name, person.first_name, person.last_name, full, *person.aliases]
    return frozenset(key for c in candidates if (key := _key(c)))


def trigger_message_ids(
    transcript: Sequence[TranscriptRow], *, sender_id: str, timestamp: int,
) -> tuple[int, ...]:
    """The Record ids of the message a tag answers, found in the window the prompt was built
        from: a row that is not Nora's, from the tagger's platform id, at the message's own
        timestamp.
    """
    return tuple(
        r.id for r in transcript
        if not r.is_nora and r.sender_id == sender_id and r.ts == timestamp
    )


class Room:
    """One tag's conversation, resolved to people. Constructed fresh per tag.

    """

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
    ) -> None:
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
        self._roster = Roster(available=False)

    @property
    def platform(self) -> str:
        """Which platform this conversation is on.

        """
        return self._platform

    @property
    def room_scope(self) -> Scope:
        return Scope(ScopeKind.ROOM, room_scope_id(self._platform, self._conversation_id))

    @property
    def access(self) -> Any:
        """The selected identity reader, absent only for explicitly unwired rooms."""
        return self._access

    @property
    def trigger_message_ids(self) -> tuple[int, ...]:
        """The Record ids of the message(s) that raised this turn (`messages.id`), read by the
            event verbs so an event a tag turn writes cites what it rests on (the withdrawal
            cascade can only reach a row through an edge).
        """
        return self._trigger_message_ids

    @property
    def tagger(self) -> PersonRef | None:
        """Who this turn is FOR, or None when the sender is unmapped.

        """
        return self._tagger

    @property
    def tagger_card_injected(self) -> bool:
        """Whether `<peer_history>` for the tagger is ALREADY in the prompt.

        """
        return self._tagger_card_injected

    async def members(self) -> RoomView:
        """The room as the platform reports it. `available=False` if it could not be read."""
        if self._view is None:
            self._roster = await self._read()
            self._view = await self._resolve(self._roster)
        elif self._access is not None and not self._access.is_file_backend:
            self._view = await self._resolve(self._roster)
        return self._view

    async def find(self, view: RoomView, name: str) -> tuple[PersonRef, ...]:
        """Every person in `view` that `name` could mean: `view.find`'s names, the same name
            with a leading `@` dropped (a tag as typed), and an Instagram `username` the
            operator recorded for them (`Persons.instagram_username_owners`, casefolded, `@`
            stripped).
        """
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
        return tuple(found.values())

    async def scope(self) -> RoomView:
        """The set a name lookup may resolve within.

        """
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
        source = self._roster_source
        if source is None:
            # No roster source wired (offline and eval compositions have no daemon to ask).
            return Roster(available=False)
        try:
            return await source.roster(conversation_id=self._conversation_id)
        except Exception:
            # `RosterSource.roster` is documented never to raise.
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
        unnamed = 0
        for account in roster.members:
            if account & self._self_ids:
                continue                      # Nora is in the room; she is not a member of it
            ref = None
            for value in sorted(account):
                if (ref := await self._resolve_account(value)) is not None:
                    break
            if ref is None:
                unnamed += 1
                continue
            # Keyed by person_id: one human holding two accounts in the same group is one person
            # in the room, not two.
            people[ref.person_id] = ref
        return RoomView(
            available=True,
            people=tuple(sorted(people.values(), key=lambda p: (p.name, p.person_id))),
            unnamed=unnamed,
        )
