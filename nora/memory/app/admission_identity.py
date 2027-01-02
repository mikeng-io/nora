"""Resolve graph references through the selected identity backend and room topology."""

from collections.abc import Awaitable, Callable, Collection, Iterable
from dataclasses import replace

from nora.access import IdentityAccess
from nora.agent.clearance import Readers
from nora.agent.lineage import LineagePolicy, section_permits
from nora.agent.whereis import circles_from_persons
from nora.domain.access_contract import Action
from nora.domain.clearance import Clearance
from nora.domain.identity import room_handle
from nora.domain.lineage import (
    MESSAGE,
    PORTAL,
    LiveRoom,
    RenderRoom,
    RoomFacts,
    room_key,
    social_subjects,
    split_room,
)
from nora.domain.live import LiveSequence
from nora.domain.managed import PersonLifecycle, Verdict
from nora.memory.domain.admission_ports import AdmissionUnavailableError
from nora.memory.domain.admission_proposals import RoomReference, RowFacts
from nora.memory.domain.retrieval import ReadingRoom
from nora.persons import Persons
from nora.policy import Policy


class AdmissionIdentity:
    def __init__(
        self,
        persons: Persons | None,
        policy: Policy,
        *,
        access: IdentityAccess | None = None,
        nora_accounts: Iterable[tuple[str, str]] = (),
        content_checks: bool = False,
        who_is_there: Callable[[str, str], Awaitable[LiveRoom]] | None = None,
    ) -> None:
        #: Who can read a room now, by its platform and address, as the due turn will read it.
        self._who_is_there = who_is_there
        if access is None:
            if persons is None:
                raise ValueError("admission requires a selected identity backend")
            access = IdentityAccess.for_files(persons, policy)
        self._access = access
        self._policy = policy
        self._rooms = LiveSequence(policy.rooms)  # Re-read: a room's location can turn off.
        self._nora_accounts = frozenset(nora_accounts)
        self._file_circles = LiveSequence(
            lambda: circles_from_persons(persons) if persons else ())
        self._lineage = LineagePolicy.from_policy(
            policy, access=access, mode="on", content_checks=content_checks,
            circles=self._file_circles,
        )

    def resolve_admission_unit(self, ref: str) -> str | None:
        """Any unit named now, also one without a room: a private chat is none of its rooms."""
        return ref if ref in self._policy.named_units() else None

    async def room(
        self, ref: str, unit: str, *, platform: str | None = None,
    ) -> RoomReference | None:
        """A room a new row is written into: a bare id without its platform names none."""
        return await self._room(ref, unit, platform=platform, bare=False)

    async def stored_room(
        self, ref: str, unit: str, *, platform: str | None = None,
    ) -> RoomReference | None:
        """A stored row's room. A row recorded before rooms carried their platform may name a
        bare id, placed by the listed room that has it."""
        return await self._room(ref, unit, platform=platform, bare=True)

    async def _room(
        self, ref: str, unit: str, *, platform: str | None, bare: bool,
    ) -> RoomReference | None:
        named_platform, room_id = split_room(ref)
        platform = named_platform or platform
        # The portal's rooms are listed nowhere: they are the ones a read knows.
        rooms = self._rooms if platform != PORTAL else await self._portal_rooms(unit)
        if ref.startswith("room:"):
            matches = [room for room in rooms if room.unit == unit
                       and (platform is None or room.platform == platform)
                       and room_handle(room_key(room.platform, room.primary_id)) == ref]
            if len(matches) != 1:
                return None
        elif platform is None and not bare:
            matches = []
        else:
            matches = [room for room in rooms if room_id in room.ids
                       and (platform is None or room.platform == platform)]
        local = [room for room in matches if room.unit == unit]
        if not matches and named_platform is None:  # Legacy labels within this unit.
            local = matches = [r for r in self._rooms if r.label == ref and r.unit == unit]
        focus = local or matches
        if len(focus) != 1:
            return None
        selected = focus[0]
        try:
            direct = await self._access.direct_addresses(selected.platform)
        except Exception as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc
        return RoomReference(
            room_key(selected.platform, selected.primary_id),
            selected.unit,
            not selected.ids.isdisjoint(direct),
            selected.location,
        )

    async def _portal_rooms(self, unit: str) -> tuple[RoomFacts, ...]:
        try:
            return await self._lineage.portal_rooms(unit)
        except Exception as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def identity(self, ref: str) -> str | None:
        try:
            person = await self._access.person(ref)
        except Exception as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc
        return person.person_id if person is not None else None

    async def may_speak(self, platform: str, conversation_id: str, person: str) -> bool:
        """Whether this identity may speak in the room now; raises when it cannot be told."""
        return await self._may(Action.SPEAK, platform, conversation_id, person)

    async def may_see(self, room: str, person: str) -> bool:
        """Whether the room is this identity's portal room or one it may read now."""
        platform, conversation_id = split_room(room)
        if platform is None or platform == PORTAL:
            return platform is not None and conversation_id == person
        return await self._may(Action.VIEW, platform, conversation_id, person)

    async def _may(self, act: Action, platform: str, conversation_id: str, person: str) -> bool:
        try:
            verdict = (await self._access.permitted(
                platform=platform, conversation_id=conversation_id, person_id=person,
                permit=act)).verdict
        except Exception as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc
        if verdict is Verdict.UNAVAILABLE:
            raise AdmissionUnavailableError(commit_uncertain=False)
        return verdict is Verdict.ALLOWED

    async def audience(self, unit: str, room: str) -> ReadingRoom | None:
        """The delivery room read as admission reads it: its configured roster, for a
        background read; delivery reads the live room again."""
        destination = await self.stored_room(room, unit)
        if destination is None:
            return None
        platform, room_id = split_room(destination.id)
        if platform is None:
            return None
        try:
            target = await self._configured(platform, room_id, unit, destination)
        except Exception as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc
        if target is None or target.live is None:
            return None
        return ReadingRoom(platform, room_id, live=target.live, expected_unit=unit)

    async def clearances(self, unit: str, rooms: Iterable[str]) -> list[Clearance]:
        """What the configured people of each room may be shown, where it is known who they are."""
        try:
            return [(await Readers(self._access, self._lineage).clearance_for(
                        place.platform, place.conversation_id, place.live))[1]
                    for room in rooms if (place := await self.audience(unit, room))]
        except Exception as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def _configured(
        self, platform: str, room_id: str, unit: str, destination: RoomReference,
    ) -> RenderRoom | None:
        """The room with its configured roster as the live one: a direct room's holder."""
        target = await self._lineage.read_room(platform=platform, conversation_id=room_id)
        if target.room is None or target.room.unit != unit:
            return None
        people, unnamed = target.room.persons, 0
        if target.room.unnamed:
            people, unnamed = target.room.in_room, 1
        if destination.is_dm:
            holder = await self._access.direct_holder(platform, room_id)
            if holder is None:
                return None
            people, unnamed = frozenset({holder}), 0
            target = replace(target, room=replace(target.room, persons=people, present=people))
        return target.with_live(
            LiveRoom(people, unnamed, recorded=not destination.is_dm)
            if people is not None else None)

    async def circles_around(self, unit: str, room: str) -> dict[str, frozenset[str]]:
        """The location circles that hold everyone of a room, each with every id of its people:
        what may be told there of a saved place. None where location is off, or where the room's
        people are not known."""
        destination = await self.stored_room(room, unit)
        if destination is None or destination.unit != unit or not destination.location:
            return {}
        platform, room_id = split_room(destination.id)
        target = (await self._configured(platform, room_id, unit, destination)
                  if platform is not None else None)
        people = target.room.persons if target is not None and target.room is not None else None
        if not people:
            return {}
        if self._access.is_file_backend:
            circles = {circle.circle_id: circle.person_ids for circle in self._file_circles}
        else:
            circles = await self._access.current_circles()
        around = {}
        for circle, held in sorted(circles.items()):
            if people <= held:
                ids = [await self._access.identity_ids(person) for person in sorted(held)]
                if None in ids:
                    raise AdmissionUnavailableError(commit_uncertain=False)
                around[circle] = frozenset(known for family in ids for known in family or ())
        return around

    async def delivery_permits(self, row: RowFacts, destination: RoomReference) -> bool:
        platform, room_id = split_room(destination.id)
        if platform is None:
            return False
        try:
            # Admission checks the configured audience. Delivery checks the live room again.
            target = await self._configured(platform, room_id, row.unit, destination)
            if target is None:
                return False
            if not all(
                entries and section_permits(entries, target, origin=row.origin_room)
                for _, entries in row.lineage.sections
            ) and not (target.room is not None and target.room.tells_across_rooms and any(
                one.permits(row.lineage.to_json(), origin=row.origin_room, source=row.kind)
                for one in await self.clearances(row.unit, (destination.id,)))):
                return False
            if not destination.is_dm and await self._closed_there(row, target, platform, room_id):
                return False
            subjects = social_subjects(row.lineage)
            return not subjects or not await self._access.social_off_ids(subjects)
        except Exception as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def _closed_there(
        self, row: RowFacts, target: RenderRoom, platform: str, room_id: str,
    ) -> bool:
        """Whether those who can read the room now may not be told what the row rests on."""
        # Somebody nobody registered may be on no stored list, and the plan would be held until
        # it ends. Where nobody can say who is there, delivery asks.
        here = target.room.references if target.room is not None else frozenset()
        if self._who_is_there is None or (target.links == () and all(
                entry.kind == MESSAGE and entry.origin in here for entry in row.lineage.entries())):
            return False  # What was said in a room is open to whoever is there.
        live = await self._who_is_there(platform, room_id)
        if not live.available or live.degraded or not (live.person_ids or live.unnamed):
            return False
        _, clearance = await Readers(self._access, self._lineage).clearance_for(
            platform, room_id, live)
        return not clearance.permits(
            row.lineage.to_json(), origin=row.origin_room, source=row.kind, record=row.id)

    async def social_off(self, person: str) -> bool:
        """Whether this person switched off social reading: their posts are no longer recorded."""
        try:
            return await self._access.social_off(person)
        except Exception as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def is_active_member(self, person: str, unit: str) -> bool:
        """Active, and a member of the unit by the rule registration places rows with."""
        try:
            if await self._access.person_lifecycle(person) is not PersonLifecycle.ACTIVE:
                return False
            return unit in await self._access.member_units(person)
        except Exception as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    def is_nora(self, platform: str | None, sender: str | None) -> bool:
        if platform is None or not sender:
            return False
        return (platform, sender) in self._nora_accounts

    async def references(
        self,
        unit: str,
        *,
        rooms: Collection[str],
        identities: Collection[str],
        principals: Collection[str],
    ) -> tuple[dict[str, RoomReference | None], dict[str, str | None]]:
        room_refs = {ref: await self.room(ref, unit) for ref in rooms}
        identity_refs = {ref: await self.identity(ref) for ref in set(identities)}
        for ref in set(principals):
            identity_refs[ref] = "nora" if ref == "nora" else await self.identity(ref)
        return room_refs, identity_refs
