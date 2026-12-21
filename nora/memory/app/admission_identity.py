"""Resolve graph references through the selected identity backend and room topology."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy, section_permits
from nora.agent.whereis import circles_from_persons
from nora.domain.identity import room_handle
from nora.domain.lineage import (
    ROW,
    Lineage,
    LiveRoom,
    room_key,
    social_subjects,
    split_room,
    unresolved,
)
from nora.domain.live import LiveSequence
from nora.domain.managed import PersonLifecycle
from nora.memory.domain.admission_ports import AdmissionUnavailableError
from nora.memory.domain.admission_proposals import RoomReference, RowFacts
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
    ) -> None:
        if access is None:
            if persons is None:
                raise ValueError("admission requires a selected identity backend")
            access = IdentityAccess.for_files(persons, policy)
        self._access = access
        self._units = frozenset(policy.unit_workspaces())
        self._rooms = policy.rooms()
        self._nora_accounts = frozenset(nora_accounts)
        self._lineage = LineagePolicy.from_policy(
            policy, access=access, mode="on", content_checks=content_checks,
            circles=LiveSequence(lambda: circles_from_persons(persons) if persons else ()),
        )

    def resolve_admission_unit(self, ref: str) -> str | None:
        return ref if ref in self._units else None

    async def room(
        self, ref: str, unit: str, *, platform: str | None = None,
    ) -> RoomReference | None:
        named_platform, room_id = split_room(ref)
        platform = named_platform or platform
        if ref.startswith("room:"):
            matches = [room for room in self._rooms if room.unit == unit
                       and (platform is None or room.platform == platform)
                       and room_handle(room_key(room.platform, room.primary_id)) == ref]
            if len(matches) != 1:
                return None
        else:
            matches = [room for room in self._rooms if room_id in room.ids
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

    async def identity(self, ref: str) -> str | None:
        try:
            person = await self._access.person(ref)
        except Exception as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc
        return person.person_id if person is not None else None

    async def delivery_permits(self, row: RowFacts, destination: RoomReference) -> bool:
        return await self._permits(row.unit, row.lineage, row.origin_room, destination)

    async def shows(self, unit: str, room: str, item: Mapping[str, object]) -> bool:
        """Whether the delivery room may be shown a recorded item now, by its exposure and
        lineage. What cannot be told is not shown."""
        destination = await self.room(room, unit)
        exposure = item.get("exposure")
        if destination is None or exposure == "operator" or (
            exposure == "location" and not destination.location
        ):
            return False
        raw, origin = item.get("lineage"), item.get("origin_room")
        recorded = origin if isinstance(origin, str) else None
        lineage = Lineage.from_json(raw)
        if not lineage.sections:
            if recorded is None:
                return False  # Unknown limits and no room of its own: it shows nowhere.
            # Unknown limits keep an item in the room it was recorded in.
            lineage = Lineage.of({ROW: (unresolved(recorded),)})
        return await self._permits(unit, lineage, recorded, destination)

    async def _permits(
        self, unit: str, lineage: Lineage, origin_room: str | None, destination: RoomReference,
    ) -> bool:
        platform, room_id = split_room(destination.id)
        if platform is None:
            return False
        try:
            target = await self._lineage.read_room(platform=platform, conversation_id=room_id)
            if target.room is None or target.room.unit != unit:
                return False
            people = target.room.persons
            if destination.is_dm:
                holder = await self._access.direct_holder(platform, room_id)
                if holder is None:
                    return False
                people = frozenset({holder})
                target = replace(target, room=replace(
                    target.room, persons=people, present=people))
            # Admission checks the configured audience. Delivery checks the live room again.
            target = target.with_live(LiveRoom(people) if people is not None else None)
            if not all(
                entries and section_permits(entries, target, origin=origin_room)
                for _, entries in lineage.sections
            ):
                return False
            subjects = social_subjects(lineage)
            return not subjects or not await self._access.social_off_ids(subjects)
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
