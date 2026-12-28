"""Who is told that something Nora holds changed: whoever the member rule shows the row to.

A change names a unit and each row's `[kind, part, exposure, origin room, identities, lineage]`,
ids only; a line carries the row it leaves, never its far end, which is not checked. The member
rule itself decides, under the scope the member authority minted (query-engine.md «Authority»).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nora.domain.api import ContractName
from nora.domain.changes import Change, ChangeView
from nora.memory.domain.holdings import SENT_PARTS
from nora.memory.domain.member_scope import (
    MemberScope,
    Place,
    evidence_rooms,
    member_permits,
    place_room,
)

_KINDS = frozenset({"claim", "intention", "edge"})


def _image(raw: Any) -> tuple[str, dict[str, Any]] | None:
    """A row's source and the image the member rule reads, or None."""
    # None when any part is not of the type the trigger publishes: a forged key is never read.
    if not isinstance(raw, list) or len(raw) != 6:
        return None
    kind, part, exposure, room, identities, lineage = raw
    if not (isinstance(kind, str) and kind in _KINDS and isinstance(exposure, str)
            and all(value is None or isinstance(value, str) for value in (part, room))
            and isinstance(identities, list) and all(isinstance(p, str) for p in identities)
            and isinstance(lineage, list | dict)):
        return None
    image: dict[str, Any] = {"exposure": exposure, "origin_room": room,
                             "identities": identities, "lineage": lineage}
    if part is not None:
        image["part"] = part
    return kind, image


def _shown(scope: MemberScope, kind: str, image: Mapping[str, Any]) -> bool:
    if kind == "claim" and image.get("part") not in SENT_PARTS:
        return False  # Never sent: a sighting, a grade, a lesson or a skill.
    refs = evidence_rooms(image.get("origin_room"), image.get("lineage")) or frozenset()
    places: dict[str, Place] = {}
    for ref in refs:
        placed = place_room(scope, ref)
        if placed is not None:
            places[ref] = placed
    # Forgotten and social rows publish nothing as shown, and social evidence leaves a row's
    # rooms unknown, which the rule refuses on its own.
    return member_permits(scope, source=kind, image=image, places=places, removed=False,
                          social_blocked=False)


def key_shown(scope: MemberScope, key: str) -> bool:
    """Whether every row of one published key is one the member rule shows under `scope`; a key
    that is not JSON, or nested past reading, shows nothing."""
    try:
        rows = json.loads(key)
        if not isinstance(rows, list) or not rows:
            return False
        images = [_image(raw) for raw in rows]
        return all(found is not None and _shown(scope, *found) for found in images)
    except (ValueError, RecursionError):
        return False


def _reach(scope: MemberScope) -> tuple[frozenset[str], ...]:
    """What a scope lets its person be shown, each part compared on its own."""
    own = scope.own_rooms if scope.direct else frozenset()
    return (scope.rooms, own, scope.viewer_ids, scope.location_rooms & scope.rooms,
            frozenset({"direct"}) if scope.direct else frozenset())


@dataclass(frozen=True)
class HoldingsView:
    """One person's member scope in each unit they read, as the member authority minted it."""

    scopes: Mapping[str, MemberScope]

    def sees(self, change: Change) -> bool:
        """A holdings change one of whose rows the member rule shows this person."""
        if change.contract is not ContractName.GRAPH or len(change.scope) < 2:
            return False
        scope = self.scopes.get(change.scope[0])
        return scope is not None and any(key_shown(scope, key) for key in change.scope[1:])

    def lost_since(self, earlier: ChangeView) -> bool:
        if not isinstance(earlier, HoldingsView):
            return True
        for unit, before in earlier.scopes.items():
            now = self.scopes.get(unit)
            if now is None or not now.before.records <= before.before.records or any(
                    not was <= is_ for was, is_ in zip(
                        _reach(before), _reach(now), strict=True)):
                return True
        return False

    def gained_since(self, earlier: ChangeView) -> bool:
        return isinstance(earlier, HoldingsView) and earlier.lost_since(self)
