"""Fix the managed audience and compile the lineage permits before searching."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from nora.access import IdentityAccess, SocialPreferenceUnavailableError
from nora.agent.lineage import LineagePolicy, entry_permits, section_permits
from nora.domain.lineage import (
    MESSAGE,
    PLAY,
    PORTAL,
    PRESENCE,
    UNRESOLVED,
    Lineage,
    LineageEntry,
    RenderRoom,
    RoomFacts,
    message,
    room_key,
    social_subjects,
    split_room,
)
from nora.domain.managed import AccessUnreadError, room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.memory.domain.registration import PROTECTED_ITEM_SOURCES
from nora.memory.domain.retrieval import (
    ReaderAuthority,
    ReadingRoom,
    RetrievalScope,
    RetrievalUnavailableError,
)


def _rooms(room: RoomFacts) -> frozenset[str]:
    full = frozenset(room_key(room.platform, ref) for ref in room.ids)
    # A bare id of a portal room is a person's id, never a reference to the room.
    return full if room.platform == PORTAL else room.ids | full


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

    async def unit_room_index(
        self, unit: str,
    ) -> tuple[tuple[RoomFacts, ...], dict[str, str], frozenset[str]]:
        rooms = tuple(r for r in self._lineage.rooms if r.unit == unit and r.primary_id)
        addresses = await self.access.direct_addresses_on({r.platform for r in rooms})
        refs: dict[str, set[str]] = defaultdict(set)
        direct: set[str] = set()
        for room in rooms:
            key = room_key(room.platform, room.primary_id)
            for alias in _rooms(room):
                refs[alias].add(key)
            if room.ids & addresses[room.platform]:
                direct.add(key)
        portals = await self._lineage.portal_rooms(unit)
        for room in portals:
            key = room_key(PORTAL, room.primary_id)
            refs.update({alias: {key} for alias in _rooms(room)})
            direct.add(key)
        rooms = (*rooms, *portals)
        keys = {ref: next(iter(options)) for ref, options in refs.items() if len(options) == 1}
        return rooms, keys, frozenset(ref for ref, key in keys.items() if key in direct)

    async def _unit_audiences(
        self, rooms: Iterable[RoomFacts], dm_rooms: frozenset[str], target: RenderRoom,
    ) -> tuple[frozenset[str], frozenset[str], bool]:
        """The unit's shared rooms: who may be told of play, who shares documents, any unknown."""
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
            ), self._document_rooms(shared), False
        if not shared:
            return frozenset(), frozenset(), False
        scopes = tuple(
            Scope(ScopeKind.ROOM, room_scope_id(r.platform, r.primary_id)) for r in shared
        )
        snapshot = await self.access.lineage_snapshot(scopes)
        people = {
            person
            for members in snapshot.present.values()
            if len(members) > 1
            for person in members
        }
        return frozenset(
            people
            | {former for former, canonical in snapshot.aliases.items() if canonical in people}
        ), self._document_rooms(
            replace(r, persons=snapshot.members[scope.id])
            for r, scope in zip(shared, scopes, strict=True)), snapshot.unknown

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
                play_audience, documents, unknown = await self._unit_audiences(
                    rooms, dm_rooms, target)
                target = replace(target, unknown_members=unknown)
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
                or (here.persons is None and (rendered.live is None or not rendered.live.available))
            ):
                raise RetrievalUnavailableError("reading_room_unavailable")
            rooms = tuple(r for r in rendered.rooms if r.unit == here.unit and r.platform != PORTAL)
            direct = {platform: await self.access.direct_addresses(platform)
                      for platform in {r.platform for r in rooms}}
            dm_rooms = frozenset(
                alias for r in rooms if r.ids & direct[r.platform] for alias in _rooms(r)
            )
            if here.platform == PORTAL:
                rendered = replace(rendered, rooms=tuple([
                    await self._held(r) if room_key(r.platform, r.primary_id) in dm_rooms else r
                    for r in rendered.rooms]))
                # The room it was asked for, and no other person's: a portal room is direct.
                rooms, dm_rooms = (*rooms, here), dm_rooms | _rooms(here)
            key = room_key(here.platform, here.primary_id or room.conversation_id)
            room_keys = {
                alias: room_key(r.platform, r.primary_id)
                for r in rooms if r.primary_id for alias in _rooms(r)
            }
            search_rooms = frozenset(
                alias for source in (*rooms, here) for alias in _rooms(source)
                if entry_permits(message(alias), rendered, origin=None)
            )
            scope = RetrievalScope(
                here.unit, key, key in dm_rooms, self._audience(rendered, concerns), frozenset(),
                as_of, room_keys,
                search_rooms=search_rooms,
                search_dm_rooms=dm_rooms, document_rooms=self._document_rooms((here,)),
                unsettled=self._lineage.unsettled(here.unit),
            )
            return rendered, scope, dm_rooms
        except RetrievalUnavailableError:
            raise
        except Exception as exc:
            raise RetrievalUnavailableError(read_cause(exc)) from exc


def read_cause(exc: Exception, outage: str = "access_view_unavailable") -> str:
    """The cause of a failed access read: `outage`, or a fault that waiting will not mend."""
    down = (OSError, SQLAlchemyError, AccessUnreadError, SocialPreferenceUnavailableError)
    return outage if isinstance(exc, down) else "access_view_failed"


def unit_permits(scope: RetrievalScope, source: str, origin: str | None, raw: Any) -> bool:
    if origin is None and source in ("messages", "graph_exchange"):
        return False
    rooms = scope.search_rooms or frozenset()
    if source == "claim":
        rooms |= scope.search_dm_rooms
    entries = tuple(Lineage.from_json(raw, origin=origin).entries())
    participants = {entry.subject for entry in entries if entry.kind == PLAY}
    if participants and scope.play_audience is not None and not participants <= scope.play_audience:
        return False
    return (origin is None or origin in rooms) and all(
        (entry.origin in rooms if entry.origin is not None else entry.kind != UNRESOLVED)
        for entry in entries
    )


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


def _permits(
    raw: Any, target: RenderRoom, *, origin: str | None, source: str,
    dm_rooms: frozenset[str], reading_room: str,
) -> bool:
    if raw in ({}, []):
        # What she did and what came of it states no limits, so it keeps to the room it was in.
        return (origin is None or source not in PROTECTED_ITEM_SOURCES
                or section_permits((), target, origin=origin))
    lineage = Lineage.from_json(raw, origin=origin)
    if not lineage.sections:
        return section_permits((), target, origin=origin)
    participants = {entry.subject for entry in lineage.entries() if entry.kind == PLAY}
    if participants:
        live = target.live
        if live is not None and (
            not live.available or live.degraded or not participants <= live.person_ids
        ):
            return False
        if reading_room in dm_rooms and (
            target.room is None or target.room.persons != participants or len(participants) != 1
        ):
            return False
    if source not in ("claim", "edge"):
        return all(
            section_permits(entries, target, origin=origin) for _, entries in lineage.sections
        )

    here = target.room

    def crosses(source_room: str | None) -> bool:
        """The web app shows what came from a direct room to that room's holder alone."""
        return here is None or here.platform != PORTAL or (bool(here.persons) and any(
            room.persons == here.persons for room in target.resolve(source_room)))

    def own_presence(entry: LineageEntry) -> bool:
        """The web app shows its holder a claim, and its links, resting on where they were."""
        return (entry.kind == PRESENCE and entry.subject is not None and here is not None
                and here.platform == PORTAL
                and (origin not in dm_rooms or here.is_room(origin) or crosses(origin))
                and here.persons == frozenset({target.canonical(entry.subject)}))

    def claim_entry_permits(entry: LineageEntry) -> bool:
        if own_presence(entry):
            return True
        if (source == "claim" and origin in dm_rooms and entry.origin in dm_rooms
                and entry.kind in (MESSAGE, UNRESOLVED) and crosses(entry.origin)):
            # A claim may be read across a DM boundary while its evidence stays in the DM.
            return entry_permits(replace(entry, origin=reading_room), target, origin=reading_room)
        return entry_permits(entry, target, origin=origin)

    return all(
        all(claim_entry_permits(entry) for entry in entries)
        if entries else section_permits(entries, target, origin=origin)
        for _, entries in lineage.sections
    )
