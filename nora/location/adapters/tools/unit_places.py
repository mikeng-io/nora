"""The places people saved for a unit, as Nora's tools look them up in that unit's conversations."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from nora.location.domain.saved_places import UnitPlace, name_key

log = logging.getLogger("nora.tools")


@dataclass(frozen=True, slots=True)
class UnitPlaces:
    """The unit's places that may be named here. `unread` holds the names of those of which nobody
    could tell whether they may: such a name is told to nobody and looked up nowhere."""

    named: tuple[UnitPlace, ...] = ()
    unread: frozenset[str] = frozenset()


async def unit_places_here(deps: Any) -> UnitPlaces | None:
    """The places of this conversation's unit, none where they are not for whoever is listening,
    and None when they could not be read."""
    unit = deps.read_unit()
    if deps.unit_places is None or not unit:
        return UnitPlaces()
    try:
        now_ms = deps._now_ms()
        places = tuple([place for place in await deps.unit_places(unit)
                        if place.saved_at.timestamp() * 1000 <= now_ms])
        if not places:
            return UnitPlaces()
        clearance = await deps.clearance()
    except Exception as exc:  # noqa: BLE001 — could not check, never "none"; names no place
        log.error("unit places read failed: %s", type(exc).__name__)
        return None
    if clearance is not None and clearance.permits(None, origin=None, source="presence_places"):
        return UnitPlaces(places)
    unread = clearance is None or clearance.location_unread
    return UnitPlaces(unread=frozenset(name_key(p.name) for p in places) if unread else frozenset())
