"""Fix the managed audience and compile the lineage permits before searching."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy, entry_permits, section_permits
from nora.domain.lineage import (
    MESSAGE,
    UNRESOLVED,
    Lineage,
    LineageEntry,
    RenderRoom,
    RoomFacts,
    message,
    room_key,
)
from nora.memory.domain.admission import social_subjects
from nora.memory.domain.retrieval import ReadingRoom, RetrievalScope, RetrievalUnavailableError


def _rooms(room: RoomFacts) -> frozenset[str]:
    return room.ids | {room_key(room.platform, ref) for ref in room.ids}


class RetrievalAccess:
    def __init__(self, access: IdentityAccess, lineage: LineagePolicy) -> None:
        self.access = access
        self._lineage = replace(lineage, mode="on", _access=access)

    async def authority(
        self, room: ReadingRoom, concerns: frozenset[str], as_of: datetime | None,
    ) -> tuple[RenderRoom, RetrievalScope, frozenset[str]]:
        try:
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
            rooms = tuple(r for r in rendered.rooms if r.unit == here.unit)
            direct = {platform: await self.access.direct_addresses(platform)
                      for platform in {r.platform for r in rooms}}
            dm_rooms = frozenset(
                alias for r in rooms if r.ids & direct[r.platform] for alias in _rooms(r)
            )
            live = rendered.live
            people = concerns | (here.persons or frozenset())
            if live is not None:
                people |= live.person_ids
            audience = frozenset(rendered.canonical(person) for person in people)
            if self.access.is_file_backend:
                audience |= frozenset(
                    alias for person in audience for alias in self.access.former_ids_for(person)
                )
            else:
                audience |= frozenset(
                    alias for alias in rendered.aliases if rendered.canonical(alias) in audience
                )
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
                here.unit, key, key in dm_rooms, audience, frozenset(), as_of, room_keys,
                audience_complete=not room.require_live_for_exclusions or (
                    here.persons is not None and live is not None and live.available
                    and not live.degraded and not live.unnamed
                ),
                search_rooms=search_rooms,
                search_dm_rooms=dm_rooms,
            )
            return rendered, scope, dm_rooms
        except RetrievalUnavailableError:
            raise
        except Exception as exc:
            raise RetrievalUnavailableError("access_view_unavailable") from exc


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
    dm_rooms: frozenset[str], reading_room: str, derived: bool,
) -> bool:
    lineage = Lineage.from_json(raw, origin=origin)
    if raw in ({}, []):
        return not derived or origin is not None
    if not lineage.sections:
        return section_permits((), target, origin=origin)
    if source != "claim" or origin not in dm_rooms:
        return all(
            section_permits(entries, target, origin=origin) for _, entries in lineage.sections
        )

    def claim_entry_permits(entry: LineageEntry) -> bool:
        if entry.origin in dm_rooms and entry.kind in (MESSAGE, UNRESOLVED):
            # A claim may be read across a DM boundary while its evidence stays in the DM.
            return entry_permits(replace(entry, origin=reading_room), target, origin=reading_room)
        return entry_permits(entry, target, origin=origin)

    return all(
        all(claim_entry_permits(entry) for entry in entries)
        if entries else section_permits(entries, target, origin=origin)
        for _, entries in lineage.sections
    )
