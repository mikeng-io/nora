"""Resolve graph references through the selected identity backend and room topology."""

from collections.abc import Collection, Iterable
from dataclasses import replace

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy, excluded, section_permits
from nora.agent.whereis import circles_from_persons
from nora.domain.lineage import LiveRoom, room_key, split_room
from nora.domain.live import LiveSequence
from nora.memory.domain.admission import social_subjects
from nora.memory.domain.admission_ports import AdmissionUnavailableError
from nora.memory.domain.admission_proposals import RoomReference, RowFacts
from nora.persons import Persons
from nora.platform.whatsapp.jid import is_lid_jid, is_phone_jid, lid_form, parse_jid, phone_form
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
        matches = [
            room
            for room in self._rooms
            if room_id in room.ids and (platform is None or room.platform == platform)
        ]
        local = [room for room in matches if room.unit == unit]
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
        )

    async def identity(self, ref: str) -> str | None:
        try:
            person = await self._access.person(ref)
        except Exception as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc
        return person.person_id if person is not None else None

    async def delivery_permits(self, row: RowFacts, destination: RoomReference) -> bool:
        platform, room_id = split_room(destination.id)
        if platform is None:
            return False
        try:
            target = await self._lineage.read_room(platform=platform, conversation_id=room_id)
            if target.room is None or target.room.unit != row.unit:
                return False
            people = target.room.persons
            if destination.is_dm:
                holder = await self._dm_holder(platform, room_id)
                if holder is None:
                    return False
                people = frozenset({holder})
                target = replace(target, room=replace(target.room, persons=people))
            # Admission checks the configured audience. Delivery checks the live room again.
            target = target.with_live(LiveRoom(people) if people is not None else None)
            exclusions = (self._access.subject_id_for(person) for person in row.excluded_identities)
            if excluded(exclusions, target) or not all(
                section_permits(entries, target, origin=row.origin_room)
                for _, entries in row.lineage.sections
            ):
                return False
            subjects = social_subjects(row.lineage)
            return not subjects or not await self._access.social_off_ids(subjects)
        except Exception as exc:
            raise AdmissionUnavailableError(commit_uncertain=False) from exc

    async def _dm_holder(self, platform: str, address: str) -> str | None:
        if platform == "whatsapp" and (jid := parse_jid(address)) is not None:
            if is_phone_jid(address):
                address = phone_form(jid.user)
            elif is_lid_jid(address):
                address = lid_form(jid.user)
        holder = await self._access.resolve_ref(platform, address)
        return holder.person_id if holder is not None else None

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
