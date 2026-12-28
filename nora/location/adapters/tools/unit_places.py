"""The places people saved for a unit, as Nora's tools look them up in that unit's conversations."""

from __future__ import annotations

import logging
from typing import Any

from nora.location.domain.saved_places import UnitPlace

log = logging.getLogger("nora.tools")


async def unit_places_here(deps: Any) -> tuple[UnitPlace, ...] | None:
    """The places of this conversation's unit; none where the unit or who is listening is in
    doubt, and None when they could not be read."""
    unit = deps.read_unit()
    if deps.unit_places is None or not unit:
        return ()
    try:
        now_ms = deps._now_ms()
        places = tuple([place for place in await deps.unit_places(unit)
                        if place.saved_at.timestamp() * 1000 <= now_ms])
        if not places:
            return ()
        clearance = await deps.clearance()
    except Exception as exc:  # noqa: BLE001 — could not check, never "none"; names no place
        log.error("unit places read failed: %s", type(exc).__name__)
        return None
    if clearance is None:
        return None
    return places if clearance.permits(None, origin=None, source="presence_places") else ()
