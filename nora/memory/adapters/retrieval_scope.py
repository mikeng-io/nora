"""Fix the managed audience and compile the lineage permits before searching."""

import asyncio
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from nora.access import IdentityAccess, SocialPreferenceUnavailableError
from nora.agent.lineage import LineagePolicy, entry_permits
from nora.domain.lineage import (
    FACE,
    MESSAGE,
    PERCEPTION,
    PLAY,
    PORTAL,
    PRESENCE,
    SOCIAL,
    UNRESOLVED,
    Lineage,
    LineageEntry,
    LineageSnapshot,
    RenderRoom,
    RoomFacts,
    message,
    room_key,
    social_subjects,
    split_room,
    unresolved,
)
from nora.domain.managed import AccessUnreadError, room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.memory.domain.retrieval import (
    ReaderAuthority,
    ReadingRoom,
    RetrievalScope,
    RetrievalUnavailableError,
)

_NOTHING_ASKED = LineageSnapshot({}, {}, (), {})


class RetrievalAccess:
    def __init__(self, access: IdentityAccess, lineage: LineagePolicy) -> None:
        self.access = access
        self._lineage = replace(lineage, mode="on", _access=access)

    def _document_rooms(self, rooms: Iterable[RoomFacts]) -> frozenset[str]:
        """The rooms whose own people are all known, by who each is for today."""
        managed = not self.access.is_file_backend  # Its rooms name only identities.
        people = self.access.persons_view().by_person.keys()
        return frozenset(
            room_key(room.platform, cid) for room in rooms
            if room.persons and (managed or room.persons <= people) for cid in room.ids
        )

    async def _held(self, room: RoomFacts) -> RoomFacts:
        """A direct room with its holder as its people: its member list may name nobody."""
        holder = await self.access.direct_owner(room.platform, room.primary_id)
        return replace(room, persons=frozenset({holder} if holder is not None else ()))

    async def _holders_chats(
        self, rendered: RenderRoom, here: RoomFacts, dm_rooms: frozenset[str],
    ) -> tuple[RenderRoom, tuple[RoomFacts, ...]]:
        """`rendered` with who holds each private chat, and the holder's own web chat."""
        if here.platform == PORTAL and not here.persons:  # Its holder may not use it now.
            return replace(rendered, room=replace(here, persons=None)), ()
        listed = [r for r in rendered.rooms if r.platform != PORTAL]
        chats = [r for r in listed if r.references & dm_rooms]
        held = dict(zip(chats, await asyncio.gather(*map(self._held, chats)), strict=True))
        rooms = tuple(held.get(r, r) for r in listed)
        holder = (here.primary_id if here.platform == PORTAL
                  else await self.access.direct_owner(here.platform, here.primary_id))
        portal = self._lineage.portal_room(holder) if holder is not None else None
        if holder is None or portal is None or portal.unit != here.unit:
            return replace(rendered, rooms=rooms), ()
        portal = replace(portal, ids=portal.ids | frozenset(self.access.former_ids_for(holder)),
                         persons=frozenset({holder}))
        if here.platform == PORTAL:
            here = replace(here, ids=here.ids | portal.ids)
        elif here.persons is not None:
            here = replace(here, persons=here.persons | {holder})
        return replace(rendered, room=here, rooms=(*rooms, portal)), (portal,)

    async def unit_room_index(
        self, unit: str,
    ) -> tuple[tuple[RoomFacts, ...], dict[str, str], frozenset[str]]:
        rooms = tuple(r for r in self._lineage.rooms if r.unit == unit and r.primary_id)
        addresses = await self.access.direct_addresses_on({r.platform for r in rooms})
        refs: dict[str, set[str]] = defaultdict(set)
        direct: set[str] = set()
        for room in rooms:
            key = room_key(room.platform, room.primary_id)
            for alias in room.references:
                refs[alias].add(key)
            # One whose holder is suspended is no active address, and is private all the same.
            if room.ids & addresses[room.platform] or await self.access.direct_holder(
                    room.platform, room.primary_id) is not None:
                direct.add(key)
        portals = await self._lineage.portal_rooms(unit)
        for room in portals:
            key = room_key(PORTAL, room.primary_id)
            refs.update({alias: {key} for alias in room.references})
            direct.add(key)
        rooms = (*rooms, *portals)
        keys = {ref: next(iter(options)) for ref, options in refs.items() if len(options) == 1}
        return rooms, keys, frozenset(ref for ref, key in keys.items() if key in direct)

    async def _unit_audiences(
        self, rooms: Iterable[RoomFacts], dm_rooms: frozenset[str], target: RenderRoom,
    ) -> tuple[frozenset[str], frozenset[str], LineageSnapshot]:
        """The unit's shared rooms: who may be told of play, who shares documents, and the read."""
        shared = tuple(r for r in rooms if room_key(r.platform, r.primary_id) not in dm_rooms)
        if self.access.is_file_backend:
            people = {
                person
                for r in shared
                if r.persons is not None
                for members in ({target.canonical(p) for p in r.persons},)
                if len(members) > 1
                for person in members
            }
            return frozenset(
                people | {alias for p in people for alias in self.access.former_ids_for(p)}
            ), self._document_rooms(shared), _NOTHING_ASKED
        if not shared:
            return frozenset(), frozenset(), _NOTHING_ASKED
        scopes = tuple(
            Scope(ScopeKind.ROOM, room_scope_id(r.platform, r.primary_id)) for r in shared
        )
        snapshot = await self.access.lineage_snapshot(scopes)
        people = {
            person
            for room, members in snapshot.present.items()
            if snapshot.members[room] is not None and len(members) > 1
            for person in members
        }
        return frozenset(
            people
            | {former for former, canonical in snapshot.aliases.items() if canonical in people}
        ), self._document_rooms(
            replace(r, persons=snapshot.members[scope.id])
            for r, scope in zip(shared, scopes, strict=True)), snapshot

    def _audience(self, target: RenderRoom, concerns: frozenset[str]) -> frozenset[str]:
        people = concerns
        if target.room is not None:
            people |= target.room.in_room
        if target.live is not None:
            people |= target.live.person_ids
        audience = frozenset(target.canonical(person) for person in people)
        if self.access.is_file_backend:
            return audience | frozenset(
                alias for person in audience for alias in self.access.former_ids_for(person)
            )
        return audience | frozenset(
            alias for alias in target.aliases if target.canonical(alias) in audience
        )

    def reuse(
        self, held: ReaderAuthority, room: ReadingRoom, concerns: frozenset[str],
        as_of: datetime | None,
    ) -> tuple[RenderRoom, RetrievalScope, frozenset[str]]:
        """`authority` from the answer `held`, its audience rebuilt for these `concerns`. One
        made for another room or instant is refused."""
        if held.reading != room or held.scope.as_of != as_of:
            raise RetrievalUnavailableError("reading_authority_mismatch")
        scope = held.scope
        if not scope.whole_unit:
            scope = replace(scope, audience=self._audience(held.target, concerns))
        return held.target, scope, held.dm_rooms

    async def authority(
        self, room: ReadingRoom, concerns: frozenset[str], as_of: datetime | None,
    ) -> tuple[RenderRoom, RetrievalScope, frozenset[str]]:
        try:
            if room.whole_unit:
                if not room.expected_unit or room.conversation_id or room.platform:
                    raise RetrievalUnavailableError("unit_authority_unavailable")
                unit = room.expected_unit
                unsettled = self._lineage.unsettled(unit)  # of the same instant as the rooms
                rooms, keys, dm_rooms = await self.unit_room_index(unit)
                # This view has no human audience.
                facts = RoomFacts("", frozenset(), unit, frozenset())
                target = RenderRoom(facts, rooms=rooms, mode="on")
                play_audience, documents, snapshot = await self._unit_audiences(
                    rooms, dm_rooms, target)
                target = replace(target, unknown_members=snapshot.unknown, rooms=tuple(
                    replace(r, unnamed=room_scope_id(r.platform, r.primary_id) in snapshot.unnamed)
                    for r in rooms))
                scope = RetrievalScope(
                    unit, "", False, frozenset(), frozenset(), as_of, keys,
                    search_rooms=frozenset(keys) - dm_rooms, search_dm_rooms=dm_rooms,
                    whole_unit=True, document_rooms=documents - dm_rooms,
                    play_audience=play_audience, unsettled=unsettled,
                )
                return target, scope, dm_rooms
            rendered = await self._lineage.read_room(
                platform=room.platform, conversation_id=room.conversation_id, live=room.live,
            )
            here = rendered.room
            if (
                here is None or not here.unit
                or (room.expected_unit is not None and room.expected_unit != here.unit)
                or (here.persons is None and not here.unnamed
                    and (rendered.live is None or not rendered.live.available))
            ):
                raise RetrievalUnavailableError("reading_room_unavailable")
            rooms = tuple(r for r in rendered.rooms if r.unit == here.unit and r.platform != PORTAL)
            direct = {platform: await self.access.direct_addresses(platform)
                      for platform in {r.platform for r in rooms}}
            dm_rooms = frozenset(
                alias for r in rooms if r.ids & direct[r.platform] for alias in r.references
            )
            if private := here.platform == PORTAL or bool(here.references & dm_rooms):
                rendered, own = await self._holders_chats(rendered, here, dm_rooms)
                rooms, dm_rooms = (*rooms, *own), dm_rooms.union(*(r.references for r in own))
            key = room_key(here.platform, here.primary_id or room.conversation_id)
            room_keys = {
                alias: room_key(r.platform, r.primary_id)
                for r in rooms if r.primary_id for alias in r.references
            }
            search_rooms = frozenset(
                alias for source in (*rooms, here) for alias in source.references
                if (private or alias not in dm_rooms)
                and entry_permits(message(alias), rendered, origin=None)
            )
            scope = RetrievalScope(
                here.unit, key, private, self._audience(rendered, concerns), frozenset(),
                as_of, room_keys,
                search_rooms=search_rooms, unit_present=_unit_present(rendered),
                search_dm_rooms=dm_rooms, document_rooms=self._document_rooms((here,)),
                unsettled=self._lineage.unsettled(here.unit),
            )
            return rendered, scope, dm_rooms
        except RetrievalUnavailableError:
            raise
        except Exception as exc:
            raise RetrievalUnavailableError(read_cause(exc)) from exc


def _unit_present(target: RenderRoom) -> bool:
    """Whether everybody present is known and among the people of one of the unit's rooms."""
    here, live = target.room, target.live
    if here is None or here.persons is None or live is None or not live.everybody_known:
        return False
    people = {target.canonical(person) for room in target.rooms
              if room.unit == here.unit and room.platform != PORTAL
              for person in room.persons or ()}
    return {target.canonical(person) for person in here.persons} | live.person_ids <= people


def read_cause(exc: Exception, outage: str = "access_view_unavailable") -> str:
    """The cause of a failed access read: `outage`, or a fault that waiting will not mend."""
    down = (OSError, SQLAlchemyError, AccessUnreadError, SocialPreferenceUnavailableError)
    return outage if isinstance(exc, down) else "access_view_failed"


def name_scope(scope: RetrievalScope) -> Scope:
    """The identity scope whose names a read in `scope` shows: its unit, or its one room."""
    if scope.whole_unit:
        return Scope(ScopeKind.UNIT, scope.unit)
    platform, room = split_room(scope.room)
    if platform is None:
        raise RetrievalUnavailableError("reading_room_unavailable")
    return Scope(ScopeKind.ROOM, room_scope_id(platform, room))


async def scoped_names(
    access: IdentityAccess, scope: RetrievalScope, people: Iterable[str],
) -> dict[str, str]:
    """Each of `people` named in `scope`; one the scope cannot name is left out."""
    names: dict[str, str] = {}
    chosen = name_scope(scope)
    try:
        for ref in dict.fromkeys(people):
            if (person := await access.person_ref(ref, scope=chosen)) is not None:
                names[person.person_id] = person.name
    except Exception as exc:
        raise RetrievalUnavailableError(read_cause(exc, "anchor_identity_unavailable")) from exc
    return names


async def opted_out_rows(
    access: IdentityAccess,
    versions: Mapping[str, tuple[Mapping[str, Any], bool]],
    preferences: dict[str, bool],
) -> set[str]:
    """Resolve post authors in one batch and reuse preferences within this read."""
    by_row: dict[str, frozenset[str]] = {}
    for key, (image, revoked) in versions.items():
        if revoked:
            continue
        lineage = Lineage.from_json(image.get("lineage"), origin=image.get("origin_room"))
        authors = social_subjects(lineage)
        if isinstance(person := image.get("person"), str):
            authors |= {person}
        if authors:
            by_row[key] = authors
    subjects = {
        person for authors in by_row.values() for person in authors if person not in preferences
    }
    if subjects:
        opted_out = await access.social_off_ids(subjects)
        preferences.update((person, person in opted_out) for person in subjects)
    return {
        key for key, authors in by_row.items() if any(preferences[author] for author in authors)
    }


#: What somebody gave to the whole unit, in rows that name no room.
_GIVEN_TO_THE_UNIT = frozenset({
    "social_item", "social_item_count", "social_item_state", "social_poll", "presence_places",
})
#: What a row says about somebody, whose own rule may limit it further.
_ABOUT = frozenset({PRESENCE, PLAY, FACE, SOCIAL})


def _permits(
    raw: Any, target: RenderRoom, *, origin: str | None, source: str, scope: RetrievalScope,
    pointer: bool = False,
) -> bool:
    """The one check of docs/design/principles.md: these readers may know every source of a row."""
    lineage = Lineage.from_json(raw, origin=origin)
    entries = tuple(lineage.entries())
    if not isinstance(raw, list | tuple | dict | None) or any(
            not held for _, held in lineage.sections):
        entries += (unresolved(origin),)
    if pointer and not entries:  # It says only whom or what it names.
        return origin in (scope.search_rooms or ()) or not (
            origin is not None
            and (origin in scope.search_dm_rooms or split_room(origin)[0] == PORTAL))
    rooms = {room for room in (origin, *(entry.origin for entry in entries)) if room is not None}
    if not rooms <= (scope.search_rooms or frozenset()):
        return False
    players = {entry.subject for entry in entries if entry.kind == PLAY}
    if scope.whole_unit:
        return (
            (bool(rooms) or source not in ("messages", "graph_exchange"))
            and all(entry.kind != UNRESOLVED or entry.origin is not None for entry in entries)
            and (scope.play_audience is None or players <= scope.play_audience)
        )
    if not rooms and source == "edge" and not entries:  # It is read with both its ends.
        return True
    if entries and all(_own_whereabouts(entry, target, source) for entry in entries):
        return True
    if not rooms and not (scope.unit_present and (entries or source in _GIVEN_TO_THE_UNIT)):
        return False
    return _played_here(players, target, scope) and all(
        _entry_permits(entry, target, origin, source, scope) for entry in entries
    )


def _played_here(
    players: set[str | None], target: RenderRoom, scope: RetrievalScope,
) -> bool:
    """What was played shows only where every player is, and in a private chat to the one player."""
    if not players:
        return True
    live = target.live
    if live is not None and (not live.available or live.degraded or not players <= live.person_ids):
        return False
    return not scope.is_dm or (
        target.room is not None and target.room.persons == players and len(players) == 1)


def _own_whereabouts(entry: LineageEntry, target: RenderRoom, source: str) -> bool:
    """A claim on where its reader was, and its links, in their own web chat."""
    here = target.room
    return (
        entry.kind == PRESENCE and entry.subject is not None and source in ("claim", "edge")
        and here is not None and here.platform == PORTAL
        and here.persons == frozenset({target.canonical(entry.subject)})
    )


def _entry_permits(
    entry: LineageEntry, target: RenderRoom, origin: str | None, source: str,
    scope: RetrievalScope,
) -> bool:
    here = target.room
    if here is None:
        return False
    if _own_whereabouts(entry, target, source):
        return True
    if entry.kind in _ABOUT:
        return entry_permits(entry, target, origin=origin)
    if (entry.kind == MESSAGE and entry.origin is not None) or (
            entry.kind == PERCEPTION and entry.reads):
        return True
    # What cannot be placed stays in the room it is from, or in its holder's private chats.
    kept = entry.origin or origin
    return here.is_room(kept) or (scope.is_dm and kept in scope.search_dm_rooms)
