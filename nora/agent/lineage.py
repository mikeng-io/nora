"""Check lineage at assembly because disclosure occurs once another room sees a section. Enabled
location checks require a readable roster and approval for every member. Admission, unit scope,
opt-in, availability, credentials and leak checks remain independent of content checks. Unknown
is deny: an unpredicated kind or an entry-less section shows only in its origin room."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol, TypeVar

from ..domain.acquaintances import (
    AcquaintanceLink,
    Before,
    LinksNotRead,
    LinksUnreadError,
    closed_to,
)
from ..domain.clearance import before_in
from ..domain.lineage import (
    ACQUAINTANCE,
    FACE,
    MESSAGE,
    PERCEPTION,
    PLAY,
    PORTAL,
    PRESENCE,
    SOCIAL,
    UNRESOLVED,
    LineageEntry,
    LineageMode,
    LiveRoom,
    RenderRoom,
    RoomFacts,
)
from ..domain.live import LiveMapping, LiveSequence
from ..domain.managed import room_scope_id
from ..domain.management import Scope, ScopeKind
from ..policy import Conversation, Policy
from .room import Room
from .whereis import Circle

log = logging.getLogger("nora.agent.lineage")


class _ProfileDisclosure(Protocol):
    @property
    def location(self) -> bool: ...
    @property
    def location_subjects(self) -> tuple[str, ...]: ...


_ProfileItem = TypeVar("_ProfileItem", bound=_ProfileDisclosure)

__all__ = [
    "PREDICATES",
    "LineagePolicy",
    "entry_permits",
    "held_before",
    "links_in",
    "records_closed_to",
    "section_permits",
]

# ---- the predicates, one per kind -------------------------------------------


def _message(entry: LineageEntry, target: RenderRoom) -> bool:
    b = target.room
    if b is None:
        return False
    # The origin is the room where the words were spoken.
    if b.is_room(entry.origin):
        return True
    sources = target.resolve(entry.origin)
    if len(sources) != 1:
        # Not a room of B's unit (another unit, or no longer in the policy),
        # or ambiguous: nothing to check a subset against.
        return False
    a = sources[0]
    if a.persons is None or b.persons is None:
        return False
    if not b.persons <= a.persons:
        return False
    # Check actual members because declared lists can omit accounts that joined.
    live = target.live
    return live is not None and live.everybody_known and live.person_ids <= a.persons


def _presence(entry: LineageEntry, target: RenderRoom) -> bool:
    b, live = target.room, target.live
    if b is None or not b.location or entry.subject is None:
        return False
    if live is None or not live.available or live.degraded:
        return False
    if not target.content_checks:
        return any(entry.subject in members for members in target.circles)
    if live.unnamed > 0 or not live.person_ids:
        return False
    return any(entry.subject in members and live.person_ids <= members
               for members in target.circles)


def _listed(entry: LineageEntry, target: RenderRoom) -> bool:
    b = target.room
    return (
        b is not None and b.persons is not None
        and entry.subject is not None and entry.subject in b.in_room
    )


def _reads(entry: LineageEntry, target: RenderRoom) -> bool:
    """Require every source entry to pass and confine unknown lineage to its origin."""
    if not entry.reads:
        return target.room is not None and target.room.is_room(entry.origin)
    return all(entry_permits(r, target, origin=entry.origin) for r in entry.reads)


def _face(entry: LineageEntry, target: RenderRoom) -> bool:
    b = target.room
    if b is None:
        return False
    if b.is_room(entry.origin):
        return True
    return _listed(entry, target) and _reads(entry, target)


def _acquaintance(entry: LineageEntry, target: RenderRoom) -> bool:
    return before_in(target).permits((entry.subject,))


#: kind -> predicate. A kind absent here is unknown, and `entry_permits`
#: keeps it in the rooms named by the row and the entry.
PREDICATES: Mapping[str, Callable[[LineageEntry, RenderRoom], bool]] = {
    MESSAGE: _message,
    PRESENCE: _presence,
    FACE: _face,
    SOCIAL: _listed,
    PLAY: _listed,
    PERCEPTION: _reads,
    ACQUAINTANCE: _acquaintance,
}


def entry_permits(entry: LineageEntry, target: RenderRoom, *, origin: str | None) -> bool:
    """May B be shown something resting on `entry`? `origin` is the room the
    row carrying it was written in. Unknown evidence also keeps its own room."""
    if entry.subject is not None:
        entry = replace(entry, subject=target.canonical(entry.subject))
    predicate = PREDICATES.get(entry.kind)
    if predicate is None:
        room = target.room
        return room is not None and (origin is None or room.is_room(origin)) and (
            room.is_room(entry.origin)
            if entry.origin is not None
            else origin is not None and entry.kind != UNRESOLVED
        )
    return predicate(entry, target)


def section_permits(
    entries: Iterable[LineageEntry], target: RenderRoom, *, origin: str | None,
) -> bool:
    """Every entry passes; a section that names no source is unknown, shown only in
    its origin room."""
    listed = tuple(entries)
    if all(e.kind == ACQUAINTANCE for e in listed) and (
            target.room is None or not target.room.is_room(origin)):
        return False
    return all(entry_permits(e, target, origin=origin) for e in listed)


async def links_in(
    access: Any, unit: str,
) -> tuple[AcquaintanceLink, ...] | LinksNotRead | None:
    """Which acquaintance is whom in `unit`; None where nothing here can look."""
    read = getattr(access, "acquaintance_links", None)
    if read is None:
        return None
    try:
        return tuple(await read(unit))
    except Exception as exc:  # noqa: BLE001 - what tells of an acquaintance is closed then
        log.error("acquaintance links were not read: %s", type(exc).__name__)
        return LinksNotRead()


async def held_before(access: Any, unit: str, person: str) -> Before:
    """What was held in `unit` of one person before they joined, for the pages they alone look at.
    Raises when it cannot be told who they are."""
    ids = (person,) if access is None else await access.identity_ids(person)
    if ids is None:
        raise LookupError("nobody is known by this id")
    return closed_to(await links_in(access, unit), frozenset((person, *ids)))


async def records_closed_to(access: Any, person: str, units: Iterable[str]) -> frozenset[str]:
    """The graph ids that are closed to one person in `units`. Raises when nobody could look."""
    found = [await held_before(access, unit, person) for unit in sorted(units)]
    if any(before.unread for before in found):
        raise LinksUnreadError
    return frozenset[str]().union(*(before.records for before in found))


@dataclass(frozen=True)
class LineagePolicy:
    """The per-process half of an `RenderRoom`: every room of the policy and the
    location-sharing circles, read through the current identity/policy holders.
    `render_room` adds room B, per turn."""

    rooms: Sequence[RoomFacts] = ()
    circles: Sequence[frozenset[str]] = ()
    mode: LineageMode = "off"
    content_checks: bool = True
    _access: Any = field(default=None, repr=False, compare=False)
    _by_id: Mapping[tuple[str, str], RoomFacts] = field(
        default_factory=dict, repr=False, compare=False,
    )
    #: A person's portal room, never in `rooms`: it is found only when asked for.
    _portal: Callable[[str], RoomFacts | None] = field(
        default=lambda _: None, repr=False, compare=False,
    )
    #: What a unit's whole-server entries leave out of `rooms` only for now.
    unsettled: Callable[[str], frozenset[str]] = field(
        default=lambda _: frozenset(), repr=False, compare=False,
    )

    @classmethod
    def from_policy(
        cls, policy: Policy, *, circles: Sequence[Circle] = (),
        mode: LineageMode = "off",
        content_checks: bool = True, access: Any = None,
    ) -> LineagePolicy:
        def facts(c: Conversation) -> RoomFacts:
            return RoomFacts(
                platform=c.platform, ids=c.ids, unit=c.unit,
                persons=None if access is not None and not access.is_file_backend else c.persons,
                location=c.location, label=c.label,
                primary_id=c.primary_id,
            )

        def portal(person: str) -> RoomFacts | None:
            room = policy.conversation(PORTAL, person)
            return facts(room) if room is not None else None

        rooms = LiveSequence(lambda: tuple(facts(c) for c in policy.rooms()))
        return cls(
            rooms=rooms, circles=LiveSequence(lambda: tuple(c.person_ids for c in circles)),
            mode=mode,
            content_checks=content_checks, _access=access,
            _by_id=LiveMapping(lambda: {(r.platform, cid): r for r in rooms for cid in r.ids}),
            _portal=portal, unsettled=lambda unit: policy.registry.unsettled(unit),
        )

    def portal_room(self, person: str) -> RoomFacts | None:
        """A person's portal room, made when asked for; `None` without a primary unit."""
        return self._portal(person)

    async def portal_rooms(self, unit: str) -> tuple[RoomFacts, ...]:
        """Every known person's portal room in the primary unit, former ids as its other ids."""
        # Any id names a room of the primary unit, so this asks which unit that is. The former
        # ids are read from what `person_refs` cached: no question per person.
        held = self._portal(unit)
        if held is None or held.unit != unit:
            return ()
        return tuple(
            replace(room, ids=room.ids | frozenset(self._access.former_ids_for(person.person_id)))
            for person in await self._access.person_refs()
            if (room := self._portal(person.person_id)) is not None
        )

    def _room(self, platform: str, conversation_id: str) -> RoomFacts | None:
        if platform == PORTAL:
            return self._portal(conversation_id)
        return self._by_id.get((platform, conversation_id))

    def unit_of(self, platform: str, conversation_id: str) -> str | None:
        """The unit a listed room is of, asked of the policy alone."""
        room = self._room(platform, conversation_id)
        return room.unit if room is not None else None

    def render_room(
        self, *, platform: str, conversation_id: str, live: LiveRoom | None = None,
    ) -> RenderRoom:
        return RenderRoom(
            room=self._room(platform, conversation_id),
            rooms=tuple(self.rooms),
            circles=(tuple(self.circles)
                     if self._access is None or self._access.is_file_backend else ()),
            live=live,
            mode=self.mode,
            content_checks=self.content_checks,
        )


    async def read_room(
        self, *, platform: str, conversation_id: str, live: LiveRoom | None = None,
    ) -> RenderRoom:
        target = await self._read_people(
            platform=platform, conversation_id=conversation_id, live=live)
        if target.room is None:
            return target
        return replace(target, links=await links_in(self._access, target.room.unit))

    async def _read_people(
        self, *, platform: str, conversation_id: str, live: LiveRoom | None,
    ) -> RenderRoom:
        if self._access is None or self._access.is_file_backend or self.mode == "off":
            return self.render_room(platform=platform, conversation_id=conversation_id, live=live)
        rooms = tuple(self.rooms)
        target = self._portal(conversation_id) if platform == PORTAL else next(
            (r for r in rooms if r.platform == platform and conversation_id in r.ids), None)
        if target is None:
            return RenderRoom(None, mode=self.mode, content_checks=self.content_checks)
        portal = (target,) if platform == PORTAL else ()
        mine = (*(r for r in rooms if r.unit == target.unit), *portal)
        scopes = tuple(Scope(ScopeKind.ROOM, room_scope_id(r.platform, r.primary_id)) for r in mine)
        snapshot = await self._access.lineage_snapshot(scopes)
        selected = tuple(replace(r, persons=snapshot.members[scope.id],
                                 present=snapshot.present[scope.id],
                                 unnamed=scope.id in snapshot.unnamed)
                         for r, scope in zip(mine, scopes, strict=True))
        room = next(r for r in selected if r.platform == platform and conversation_id in r.ids)
        result = RenderRoom(room, rooms=selected, circles=snapshot.circles,
                            aliases=snapshot.aliases,
                            mode=self.mode, content_checks=self.content_checks,
                            unknown_members=snapshot.unknown,
                            circles_unread=snapshot.circles_unread)
        return result.with_live(live)


async def profile_lines_for(
    lines: tuple[_ProfileItem, ...], target: RenderRoom, room: Room,
) -> tuple[_ProfileItem, ...]:
    """Apply the location boundary, reading the roster only if needed."""
    if any(line.location for line in lines):
        target = target.with_live((await room.scope()).live())
    def permitted(line: _ProfileItem) -> bool:
        if not line.location:
            return True
        subjects = line.location_subjects
        return bool(subjects) and all(_presence(
            LineageEntry(PRESENCE, person, None), target) for person in subjects)
    return tuple(line for line in lines if permitted(line))
