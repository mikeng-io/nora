"""What a page leaves out of the graph whoever asks. None of it says who may know a record, which
`Clearance` alone decides, so each limit only ever takes away."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from nora.memory.domain.sightings import SIGHTING_PART

#: Claim parts that are about someone: shown only when every identity is the viewer.
_PERSONAL_PARTS = frozenset({"fact", "trait", "guess", "grade"})
#: Claim parts a page never shows as a row: an operator's, and one told beside its picture only.
_NEVER_A_ROW = frozenset({"lesson", SIGHTING_PART})


def on_a_page(
    source: str, image: Mapping[str, Any], *, viewer_ids: frozenset[str], private: frozenset[str],
) -> bool:
    """Whether a page may hold this row at all. `private` is the viewer's own private chat."""
    if image.get("exposure") not in ("external", "location"):
        return False
    if source == "graph_deed" or image.get("output_kind") == "handoff_note":
        return False  # Of a deed only its account leaves.
    if image.get("conversation_type") == "dm" and image.get("origin_room") not in private:
        # The address of a private chat may be nobody's any more: what it was then still holds.
        return False
    part = image.get("part")
    return part not in _NEVER_A_ROW and (
        part not in _PERSONAL_PARTS or set(image.get("identities") or ()) <= viewer_ids)


def may_leave(source: str, image: Mapping[str, Any]) -> bool:
    """Whether a row that a page holds may also be told to a model somebody else runs: no row of
    where somebody was, and no intention that has ended (docs/design/api/clients.md «MCP»)."""
    return image.get("exposure") == "external" and (
        source != "intention" or image.get("state") in ("open", "superseded"))


def told_as_account(source: str, image: Mapping[str, Any]) -> bool:
    """Whether a deed or a learned skill may be told of: its row keeps the internal exposure of
    what it was made from and stays inside. A deed of no room is of thinking over the unit, which
    only that reads."""
    return image.get("exposure") != "operator" and (
        source != "graph_deed" or image.get("origin_room") is not None)


def told_beside_a_picture(image: Mapping[str, Any]) -> bool:
    """Whether a claim is the sighting of somebody in a picture the viewer was just shown."""
    return image.get("part") == SIGHTING_PART and image.get("exposure") == "external"
