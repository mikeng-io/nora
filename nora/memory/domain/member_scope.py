"""The member authority's row rule: what one signed-in person may be shown of a unit.

Narrower than the design where a limit needs a room's roster (cognition/query-engine.md
«Authority»): a row drawn from more than one room, or resting on presence, play, social,
face or perception evidence, is left out, because a limit it cannot decide leaves the row
out. Only the deed's account crosses the internal floor (observation.md «Deeds»).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nora.domain.lineage import MESSAGE, UNRESOLVED, Lineage

#: Claim parts that are about someone: shown only when every identity is the viewer.
_PERSONAL_PARTS = frozenset({"fact", "trait", "guess", "grade"})
#: Claim parts that are never a member's to read.
_OPERATOR_PARTS = frozenset({"lesson"})
_EVIDENCE_KINDS = frozenset({MESSAGE, UNRESOLVED})
_DEED = "graph_deed"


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


def member_permits(
    scope: MemberScope,
    *,
    source: str,
    image: Mapping[str, Any],
    places: Mapping[str, Place],
    removed: bool,
    social_blocked: bool,
    open_exposure: str | None = None,
) -> bool:
    """Whether the member may be shown this row; anything not established refuses it.
    `places` holds each evidence reference the caller placed; an unplaced one refuses.
    `open_exposure` is an ended intention's exposure while open, from its history."""
    if removed or social_blocked:
        return False
    exposure = image.get("exposure")
    origin = image.get("origin_room")
    if source == "intention" and image.get("state") == "ended" and exposure == "internal":
        # A witness's close stamps it internal: it shows as it stood while open, from a room.
        if origin is None:
            return False
        exposure = open_exposure
    if source == _DEED:
        # A deed's account crosses the internal floor; a roomless deed reaches nobody.
        if origin is None or exposure == "operator":
            return False
    elif exposure not in ("external", "location"):
        return False
    if source == "nora_pass_output" and image.get("output_kind") == "handoff_note":
        return False
    part = image.get("part")
    if part in _OPERATOR_PARTS:
        return False
    if part in _PERSONAL_PARTS and not set(image.get("identities") or ()) <= scope.viewer_ids:
        return False
    refs = evidence_rooms(origin, image.get("lineage"))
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
