"""The member authority's row rule: what one signed-in person may be shown of a unit.

Narrower than the design (cognition/query-engine.md «Authority»): a row resting on presence, play,
social, face or perception evidence is left out. One drawn from several rooms is shown to whoever
may view them all, never when one is a direct one. Of a deed only its account leaves.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from nora.domain.acquaintances import Before
from nora.domain.identity import room_handle
from nora.domain.lineage import ACQUAINTANCE, MESSAGE, UNRESOLVED, Lineage, RoomFacts, room_key

#: Claim parts that are about someone: shown only when every identity is the viewer.
_PERSONAL_PARTS = frozenset({"fact", "trait", "guess", "grade"})
#: Claim parts that are never a member's to read.
_OPERATOR_PARTS = frozenset({"lesson"})
_EVIDENCE_KINDS = frozenset({MESSAGE, UNRESOLVED})
#: Sources whose rows are what someone said, word for word.
_WORDS = frozenset({"messages", "graph_exchange"})


@dataclass(frozen=True, slots=True)
class MemberScope:
    """One viewer's authority in one unit, minted from managed access by code."""

    unit: str
    viewer: str
    #: The viewer's identity and each retired id now an alias of it.
    viewer_ids: frozenset[str]
    #: Room keys of the unit's rooms the viewer may view now.
    rooms: frozenset[str]
    #: Whether the viewer holds `direct` on the unit.
    direct: bool
    #: Room keys of the unit's rooms with location disclosure on.
    location_rooms: frozenset[str] = frozenset()
    #: Every full reference, `platform:id`, of a room listed in the unit, with its room key.
    known: Mapping[str, str] = field(default_factory=dict)
    #: Room keys of the unit's direct rooms, and of those the viewer holds.
    direct_rooms: frozenset[str] = frozenset()
    own_rooms: frozenset[str] = frozenset()
    #: What was held of the viewer before they joined, which is closed to them.
    before: Before = field(default_factory=Before)


def evidence_rooms(origin: str | None, raw_lineage: Any) -> frozenset[str] | None:
    """The rooms a row's evidence was said in, or None when it cannot be established."""
    if raw_lineage is not None and not isinstance(raw_lineage, list | tuple | Mapping):
        return None
    lineage = Lineage.from_json(raw_lineage, origin=origin)
    rooms = {origin} if origin is not None else set()
    if origin is None and any(not entries for _, entries in lineage.sections):
        return None
    for entry in lineage.entries():
        if entry.kind == ACQUAINTANCE:
            continue  # It says of whom the row tells, and nothing of where that was said.
        if entry.kind not in _EVIDENCE_KINDS or entry.origin is None:
            return None
        rooms.add(entry.origin)
    return frozenset(rooms)


def full_room_refs(rooms: Iterable[RoomFacts]) -> dict[str, str]:
    """Each `platform:id` a listed room declares, its `also_ids` too, with its one room key."""
    return {
        room_key(room.platform, ref): room_key(room.platform, room.primary_id)
        for room in rooms for ref in room.ids
    }


def decide_rooms(scope: MemberScope, recorded: Mapping[str, frozenset[str]]) -> MemberScope:
    """What a room is comes from its recorded lines (`recorded`, by room key), who holds it from
    access: held now or recorded `dm` is direct; recorded `group` and never `dm` is shared; a
    room with no recorded line is neither, so no member is shown its rows."""
    direct = scope.direct_rooms | frozenset(
        key for key, kinds in recorded.items() if "dm" in kinds)
    shared = frozenset(key for key, kinds in recorded.items() if "group" in kinds) - direct
    return replace(scope, rooms=scope.rooms & shared, direct_rooms=direct)


#: Where a stored room reference was said: its room key, and for a direct room the viewer
#: when it is theirs, "" when it is another's (None for a room that is no direct room).
Place = tuple[str, str | None]


def place_room(scope: MemberScope, ref: str) -> Place | None:
    """Place a stored room reference among the unit's listed rooms, before asking what the
    viewer may view; a bare one, or one no listed room declares, is None."""
    key = scope.known.get(ref)
    if key is None:
        return None
    if key in scope.direct_rooms:
        # Another person's direct room is held by someone who is never the viewer.
        return key, scope.viewer if key in scope.own_rooms else ""
    return key, None


def shared_room(
    scope: MemberScope, granted: Mapping[tuple[str, str], str], handle: str,
) -> str | None:
    """The key of the shared room `handle` names, among the rooms access `granted` the viewer in
    this unit; None for any other, a direct room included."""
    for (platform, ref), unit in granted.items():
        key = scope.known.get(room_key(platform, ref))
        if (unit == scope.unit and key is not None and key not in scope.direct_rooms
                and room_handle(key) == handle):
            return key
    return None


def room_refs(scope: MemberScope, key: str) -> tuple[str, ...]:
    """Every full reference a row said in the room `key` may carry."""
    return tuple(sorted(ref for ref, found in scope.known.items() if found == key))


def stored_room_refs(scope: MemberScope) -> tuple[str, ...]:
    """Every stored reference of a room the viewer could be shown a row from."""
    shown = scope.rooms | (scope.own_rooms if scope.direct else frozenset())
    return tuple(sorted(ref for ref, key in scope.known.items() if key in shown))


def shows_roomless(scope: MemberScope) -> bool:
    """Whether the member is shown rows of the unit that no room said, such as its posts."""
    return bool(scope.rooms) or scope.direct


def member_permits(
    scope: MemberScope,
    *,
    source: str,
    image: Mapping[str, Any],
    places: Mapping[str, Place],
    removed: bool,
    social_blocked: bool,
    unsent: bool = False,
) -> bool:
    """Whether the member may be shown this row; anything not established refuses it.
    `places` holds each evidence reference the caller placed; an unplaced one refuses.
    `unsent` marks Nora's message never delivered, or its picture, edit, reaction or removal."""
    exposure = image.get("exposure")
    if removed or social_blocked or unsent or exposure not in ("external", "location"):
        return False
    if source == "nora_pass_output" and image.get("output_kind") == "handoff_note":
        return False
    if source == "graph_deed" or (source in _WORDS and image.get("origin_room") is None):
        # A deed leaves only as its account; words with no room could be a direct room's.
        return False
    part = image.get("part")
    if part in _OPERATOR_PARTS:
        return False
    if part in _PERSONAL_PARTS and not set(image.get("identities") or ()) <= scope.viewer_ids:
        return False
    return _in_view(scope, image, places, exposure=exposure)


def sighting_permits(
    image: Mapping[str, Any], *, removed: bool, social_blocked: bool,
) -> bool:
    """Whether the member may be told a sighting of a post they were just shown. It is asked
    beside its post only: alone, its social evidence leaves it out as any such row."""
    return (image.get("part") == "sighting" and image.get("exposure") == "external"
            and not removed and not social_blocked)


def deed_account_permits(
    scope: MemberScope, *, image: Mapping[str, Any], places: Mapping[str, Place],
    removed: bool, social_blocked: bool,
) -> bool:
    """Whether the member may be told a deed's account: its sentence, outcome and time.
    The deed row itself stays internal; a roomless or operator deed reaches nobody."""
    return image.get("origin_room") is not None and skill_account_permits(
        scope, image=image, places=places, removed=removed, social_blocked=social_blocked)


def skill_account_permits(
    scope: MemberScope, *, image: Mapping[str, Any], places: Mapping[str, Place],
    removed: bool, social_blocked: bool,
) -> bool:
    """Whether the member may be told a learned skill's account: the room limits of any row. It
    keeps the internal exposure of the deeds it was learned from, so its row stays inside; one
    learned over a whole unit has no room of its own, and its evidence decides."""
    exposure = image.get("exposure")
    if removed or social_blocked or exposure == "operator":
        return False
    return _in_view(scope, image, places, exposure=exposure)


def _in_view(
    scope: MemberScope, image: Mapping[str, Any], places: Mapping[str, Place], *, exposure: Any,
) -> bool:
    lineage = Lineage.from_json(image.get("lineage"))
    if not scope.before.permits(
            e.subject for e in lineage.entries() if e.kind == ACQUAINTANCE):
        return False
    refs = evidence_rooms(image.get("origin_room"), image.get("lineage"))
    if refs is None or any(ref not in places for ref in refs):
        return False
    rooms = {places[ref] for ref in refs}
    if not rooms:
        # A location row needs a room with location on; a roomless one has none.
        return exposure != "location" and shows_roomless(scope)
    if len(rooms) > 1 and any(holder is not None for _, holder in rooms):
        return False
    return all(_room_in_view(scope, image, place, exposure=exposure) for place in rooms)


def _room_in_view(
    scope: MemberScope, image: Mapping[str, Any], place: Place, *, exposure: Any,
) -> bool:
    room, holder = place
    if holder is not None:
        allowed = scope.direct and holder in scope.viewer_ids
    else:
        allowed = image.get("conversation_type") != "dm" and room in scope.rooms
    return allowed and (exposure != "location" or room in scope.location_rooms)
