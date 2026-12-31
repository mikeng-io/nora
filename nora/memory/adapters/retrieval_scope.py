"""Fix the managed audience and compile the lineage permits before searching."""

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from nora.access import IdentityAccess, SocialPreferenceUnavailableError
from nora.agent.clearance import Readers, is_private
from nora.agent.lineage import LineagePolicy
from nora.domain.clearance import Clearance, for_nobody
from nora.domain.lineage import (
    PORTAL,
    Lineage,
    LineageSnapshot,
    RenderRoom,
    RoomFacts,
    room_key,
    social_subjects,
    split_room,
)
from nora.domain.managed import AccessUnreadError, room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.memory.app.act_scope import remember_heard_by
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
        self._readers = Readers(access, lineage)
        self._lineage = self._readers.lineage

    async def of_oneself(self, unit: str, person: str) -> Clearance:
        """What one signed-in person may be shown of `unit` on their own pages: what their private
        chat may show them. Raises where nobody can tell, which is never that there is nothing."""
        if self.access.is_file_backend:  # A page needs somebody who signed in.
            raise RetrievalUnavailableError("member_access_unavailable")
        try:
            _, clearance = await self._readers.clearance_of(person, unit)
        except Exception as exc:
            raise RetrievalUnavailableError(read_cause(exc)) from exc
        # Who shares where they are closes only what tells of it, which is asked of each record.
        if clearance.unread:
            raise RetrievalUnavailableError("access_view_unavailable")
        return clearance

    def _document_rooms(self, rooms: Iterable[RoomFacts]) -> frozenset[str]:
        """The rooms whose own people are all known, by who each is for today."""
        managed = not self.access.is_file_backend  # Its rooms name only identities.
        people = self.access.persons_view().by_person.keys()
        return frozenset(
            room_key(room.platform, cid) for room in rooms
            if room.persons and (managed or room.persons <= people) for cid in room.ids
        )

    async def unit_room_index(
        self, unit: str,
    ) -> tuple[tuple[RoomFacts, ...], dict[str, str], frozenset[str]]:
        """A unit's rooms, each reference with its room's key, and those of private chats."""
        rooms = tuple(r for r in self._lineage.rooms if r.unit == unit and r.primary_id)
        refs: dict[str, set[str]] = defaultdict(set)
        direct: set[str] = set()
        for room in rooms:
            key = room_key(room.platform, room.primary_id)
            for alias in room.references:
                refs[alias].add(key)
            if is_private(room):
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
                    clearance=for_nobody(frozenset(keys) - dm_rooms, play_audience),
                    whole_unit=True, document_rooms=documents - dm_rooms, unsettled=unsettled,
                )
                return target, scope, dm_rooms
            rendered, clearance = await self._readers.clearance_for(
                room.platform, room.conversation_id, room.live)
            here = rendered.room
            if (
                here is None or not here.unit
                or (room.expected_unit is not None and room.expected_unit != here.unit)
                or (here.persons is None and not here.unnamed
                    and (rendered.live is None or not rendered.live.available))
            ):
                raise RetrievalUnavailableError("reading_room_unavailable")
            rooms = tuple(r for r in (here, *rendered.rooms) if r.unit == here.unit)
            private = is_private(here)
            dm_rooms = here.references if private else frozenset()
            key = room_key(here.platform, here.primary_id or room.conversation_id)
            room_keys = {
                alias: room_key(r.platform, r.primary_id)
                for r in rooms if r.primary_id for alias in r.references
            }
            scope = RetrievalScope(
                here.unit, key, private, self._audience(rendered, concerns), frozenset(), as_of,
                room_keys, clearance=clearance, document_rooms=self._document_rooms((here,)),
                unsettled=self._lineage.unsettled(here.unit),
            )
            remember_heard_by(key, heard_by(rendered, key))
            return rendered, scope, dm_rooms
        except RetrievalUnavailableError:
            raise
        except Exception as exc:
            raise RetrievalUnavailableError(read_cause(exc)) from exc


def heard_by(target: RenderRoom, key: str) -> str:
    """A fingerprint of who hears the room `key`, whether places may be told there and who shares
    where they are; empty where not everybody in it is surely known."""
    here, live = target.room, target.live
    if (here is None or here.persons is None or here.unnamed or live is None
            or not live.everybody_known or target.unknown_members or target.circles_unread):
        return ""
    people = sorted({target.canonical(who) for who in here.persons | live.person_ids})
    told = [key, people, here.location, sorted(sorted(circle) for circle in target.circles)]
    return hashlib.sha256(json.dumps(told, ensure_ascii=False).encode()).hexdigest()[:16]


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
