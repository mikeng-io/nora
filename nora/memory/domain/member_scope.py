"""The member authority's row rule: what one signed-in person may be shown of a unit.

Narrower than the design where a limit needs a room's roster (cognition/query-engine.md
«Authority»): a row drawn from more than one room, or resting on presence, play, social,
face or perception evidence, is left out, because a limit it cannot decide leaves the row
out. A deed's account is judged apart and leaves only as that account (observation.md «Deeds»).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nora.domain.lineage import MESSAGE, PLATFORMS, UNRESOLVED, Lineage, room_key, split_room
from nora.domain.whatsapp_jid import direct_addresses, direct_identifier

#: Claim parts that are about someone: shown only when every identity is the viewer.
_PERSONAL_PARTS = frozenset({"fact", "trait", "guess", "grade"})
#: Claim parts that are never a member's to read.
_OPERATOR_PARTS = frozenset({"lesson"})
_EVIDENCE_KINDS = frozenset({MESSAGE, UNRESOLVED})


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
    #: The viewer's identifiers by platform: the addresses of their own direct rooms.
    direct_ids: frozenset[tuple[str, str]] = frozenset()


def evidence_rooms(origin: str | None, raw_lineage: Any) -> frozenset[str] | None:
    """The rooms a row's evidence was said in, or None when it cannot be established."""
    if raw_lineage is not None and not isinstance(raw_lineage, list | tuple | Mapping):
        return None
    lineage = Lineage.from_json(raw_lineage, origin=origin)
    rooms = {origin} if origin is not None else set()
    if origin is None and any(not entries for _, entries in lineage.sections):
        return None
    for entry in lineage.entries():
        if entry.kind not in _EVIDENCE_KINDS or entry.origin is None:
            return None
        rooms.add(entry.origin)
    return frozenset(rooms)


#: Where a stored room reference was said: its canonical room key, and the person holding it
#: when it is a direct room (None for a room that is no direct room).
Place = tuple[str, str | None]


def place_room(scope: MemberScope, ref: str) -> Place | None:
    """Place a stored room reference as a room the viewer may view or their own direct room;
    anything else, or a reference two rooms could share, is None."""
    platform, conversation = split_room(ref)
    platforms = (platform,) if platform is not None else tuple(sorted(PLATFORMS))
    options: set[Place] = set()
    for name in platforms:
        key = room_key(name, conversation)
        if (name, direct_identifier(name, conversation)) in scope.direct_ids:
            options.add((key, scope.viewer))
        elif key in scope.rooms:
            options.add((key, None))
    return options.pop() if len(options) == 1 else None


def stored_room_refs(scope: MemberScope) -> tuple[str, ...]:
    """Every stored form of a room the viewer could be shown a row from."""
    refs: set[str] = set()
    for key in scope.rooms:
        refs.update((key, split_room(key)[1]))
    for platform, value in scope.direct_ids:
        for address in direct_addresses(platform, value):
            refs.update((room_key(platform, address), address))
    return tuple(sorted(refs))


def member_permits(
    scope: MemberScope,
    *,
    source: str,
    image: Mapping[str, Any],
    places: Mapping[str, Place],
    removed: bool,
    social_blocked: bool,
) -> bool:
    """Whether the member may be shown this row; anything not established refuses it.
    `places` holds each evidence reference the caller placed; an unplaced one refuses."""
    exposure = image.get("exposure")
    if removed or social_blocked or exposure not in ("external", "location"):
        return False
    if source == "nora_pass_output" and image.get("output_kind") == "handoff_note":
        return False
    part = image.get("part")
    if part in _OPERATOR_PARTS:
        return False
    if part in _PERSONAL_PARTS and not set(image.get("identities") or ()) <= scope.viewer_ids:
        return False
    return _in_view(scope, image, places, exposure=exposure)


def deed_account_permits(
    scope: MemberScope, *, image: Mapping[str, Any], places: Mapping[str, Place],
    removed: bool, social_blocked: bool,
) -> bool:
    """Whether the member may be told a deed's account: its sentence, outcome and time.
    The deed row itself stays internal; a roomless or operator deed reaches nobody."""
    exposure = image.get("exposure")
    if removed or social_blocked or image.get("origin_room") is None or exposure == "operator":
        return False
    return _in_view(scope, image, places, exposure=exposure)


def _in_view(
    scope: MemberScope, image: Mapping[str, Any], places: Mapping[str, Place], *, exposure: Any,
) -> bool:
    refs = evidence_rooms(image.get("origin_room"), image.get("lineage"))
    if refs is None or any(ref not in places for ref in refs):
        return False
    rooms = {places[ref] for ref in refs}
    if len(rooms) > 1:
        return False
    if not rooms:
        # A location row needs a room with location on; a roomless one has none.
        return exposure != "location" and (bool(scope.rooms) or scope.direct)
    ((room, holder),) = rooms
    if holder is not None:
        allowed = scope.direct and holder in scope.viewer_ids
    else:
        allowed = image.get("conversation_type") != "dm" and room in scope.rooms
    if exposure == "location":
        return allowed and room in scope.location_rooms
    return allowed
