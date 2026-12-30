"""Who is told that something Nora holds changed: whoever a page may show the row to.

A change names a unit and each row's `[kind, part, exposure, origin room, identities, lineage]`,
ids only; a line carries the row it leaves, never its far end, which is not checked. The person's
own clearance decides, as it does for the page (query-engine.md «Authority»).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nora.domain.api import ContractName
from nora.domain.changes import Change, ChangeView
from nora.domain.clearance import Clearance
from nora.domain.lineage import Lineage, social_subjects
from nora.memory.domain.holdings import SENT_PARTS
from nora.memory.domain.member_scope import MemberScope
from nora.memory.domain.page_limits import on_a_page

_KINDS = frozenset({"claim", "intention", "edge"})


def _image(raw: Any) -> tuple[str, dict[str, Any]] | None:
    """A row's source and the image that is asked about, or None."""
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


def _shown(
    scope: MemberScope, kind: str, image: Mapping[str, Any], opted_out: frozenset[str],
) -> bool:
    if kind == "claim" and image.get("part") not in SENT_PARTS:
        return False  # Never sent: a sighting, a grade, a lesson or a skill.
    lineage, origin = image.get("lineage"), image.get("origin_room")
    return (
        on_a_page(kind, image, viewer_ids=scope.viewer_ids, private=scope.clearance.here)
        and not social_subjects(Lineage.from_json(lineage, origin=origin)) & opted_out
        and scope.clearance.permits(lineage, origin=origin, source=kind))


def key_shown(
    scope: MemberScope, key: str, opted_out: frozenset[str] = frozenset(),
) -> bool:
    """Whether every row of one published key is one that `scope` may be shown; a key that is not
    JSON, or nested past reading, shows nothing. `opted_out` turned social reading off."""
    try:
        rows = json.loads(key)
        if not isinstance(rows, list) or not rows:
            return False
        images = [_image(raw) for raw in rows]
        return all(
            found is not None and _shown(scope, *found, opted_out) for found in images)
    except (ValueError, RecursionError):
        return False


def _opens_less(now: Clearance, before: Clearance) -> bool:
    """Whether something `before` opened is closed by `now`."""
    told = now.located or ()
    return (
        not before.here <= now.here or not before.rooms <= now.rooms
        or (before.unit and not now.unit)
        or any(not any(people <= still for still in told) for people in before.located or ())
        or now.before.closes_more_than(before.before))


@dataclass(frozen=True)
class HoldingsView:
    """One person's scope in each unit they read, as the member authority minted it."""

    scopes: Mapping[str, MemberScope]
    #: Whoever turned social reading off, under each id of theirs: their posts are in no row shown.
    opted_out: frozenset[str] = frozenset()

    def sees(self, change: Change) -> bool:
        """A holdings change one of whose rows this person may be shown."""
        if change.contract is not ContractName.GRAPH or len(change.scope) < 2:
            return False
        scope = self.scopes.get(change.scope[0])
        return scope is not None and any(
            key_shown(scope, key, self.opted_out) for key in change.scope[1:])

    def lost_since(self, earlier: ChangeView) -> bool:
        if not isinstance(earlier, HoldingsView):
            return True
        if not self.opted_out <= earlier.opted_out:
            return True
        for unit, before in earlier.scopes.items():
            now = self.scopes.get(unit)
            if now is None or not before.viewer_ids <= now.viewer_ids or not (
                    before.viewed <= now.viewed) or _opens_less(now.clearance, before.clearance):
                return True
        return False

    def gained_since(self, earlier: ChangeView) -> bool:
        return isinstance(earlier, HoldingsView) and earlier.lost_since(self)
