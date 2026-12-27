from __future__ import annotations

import logging

from nora.location.app.circles import reader_for
from nora.location.app.circles import record_result as _record
from nora.memory import remember_own_note

log = logging.getLogger("nora.tools")


def _make__place_by_coordinate(deps):
    geocoder = deps.geocoder
    metrics = deps.metrics
    _disclosed_live_addresses = deps._disclosed_live_addresses

    async def by_coordinate(lat: float, lng: float) -> dict:
        if geocoder is None:
            # Missing geocoder wiring means the location could not be checked.
            _record(metrics, "place_read", "unavailable")
            return {
                "status": "unavailable",
                "note": "I can't look up coordinates right now. Say you couldn't "
                "check. Never write the coordinate, and do not guess a place.",
            }
        try:
            lat_f = float(lat)
            lng_f = float(lng)
        except (TypeError, ValueError):
            _record(metrics, "place_read", "unavailable", reason="args")
            return {
                "status": "unavailable",
                "note": "Those aren't coordinates I can read. Ask the presence "
                "tools again for the spot.",
            }
        address = await geocoder.address_for(lat=lat_f, lng=lng_f)
        if not address:
            # The port answers None on a real miss AND on a backend failure —
            # both are «no address found», never a crash (the port's own
            # contract). `not_found` is the honest shape for both.
            _record(metrics, "place_read", "not_found")
            return {
                "status": "not_found",
                "note": "I couldn't find an address for that spot. Name it only from a stay that "
                "covers the time of the reading; a place they often go is not where they are now. "
                "Otherwise say you don't have its name. Never write the coordinate.",
            }
        _record(metrics, "place_read", "ok")
        # Screen addresses resolved this turn as stored positions so untrusted rooms cannot route
        # from a live coordinate indirectly.
        _disclosed_live_addresses.add(address.strip().casefold())
        if reader_for(deps).own_chat:
            remember_own_note(address)  # Kept from every other room, as a place's name is there.
        return {
            "status": "ok",
            "address": address,
            "lat": lat_f,
            "lng": lng_f,
            "note": "Name the place by this address, or by what people there call it. The "
                    "coordinate never goes in what you say.",
        }

    return by_coordinate
