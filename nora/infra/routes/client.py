"""Resolve place names to internal waypoints for Google Routes, including future arrivals.
Screen people upstream because only the tool layer has the roster. Keep coordinates out of
answers. Nothing here raises: every failure lands as ok, no_route or unavailable.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from .directions import Journey, candidates_note, describe, read_journey
from .http import post_json
from .places import PLACES_SEARCH_URL, Place, PlaceResolution, PlaceResolver

log = logging.getLogger("nora.routes")

ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"

# Eight seconds total per call, the same ceiling and argument as transit: it
# bounds how much of a turn a route question may spend before Nora says she
# could not check, not a latency target.
TIMEOUT_SECONDS = 8.0

# Default to transit because the group takes the bus. Unknown modes use the same fallback.
_MODES = ("TRANSIT", "DRIVE", "WALK")
DEFAULT_MODE = "TRANSIT"

# Map trams to LIGHT_RAIL because Google combines them. Avoid RAIL for MTR because it also
# includes light rail. Unknown preferences leave all modes eligible.
_TRANSIT_MODES: Mapping[str, list[str]] = {
    "bus": ["BUS"],
    "mtr": ["SUBWAY", "TRAIN"],
    "light_rail": ["LIGHT_RAIL"],
    "tram": ["LIGHT_RAIL"],
    "train": ["TRAIN"],
}

# `transitPreferences.routingPreference` — what a person asks FOR (「唔想行咁遠」/
# 「唔想轉車」), not plumbing. Same closed-enum, unknown-omitted discipline.
_ROUTING_PREFERENCES: Mapping[str, str] = {
    "less_walking": "LESS_WALKING",
    "fewer_transfers": "FEWER_TRANSFERS",
}


def _rfc3339(value: str) -> str:
    """Return an empty string to omit malformed timestamps from the Google request."""
    if not value:
        return ""
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return ""
    return value

# Request only rendered fields because Google bills by field and navigation instructions add
# cost.
ROUTES_FIELD_MASK = (
    "routes.duration,"
    "routes.distanceMeters,"
    "routes.legs.steps.transitDetails.transitLine.nameShort,"
    "routes.legs.steps.transitDetails.transitLine.name,"
    "routes.legs.steps.transitDetails.transitLine.vehicle.type,"
    "routes.legs.steps.transitDetails.transitLine.agencies.name,"
    "routes.legs.steps.transitDetails.stopDetails.departureStop.name,"
    "routes.legs.steps.transitDetails.stopDetails.departureTime,"
    "routes.legs.steps.transitDetails.stopDetails.arrivalStop.name,"
    "routes.legs.steps.transitDetails.stopDetails.arrivalTime,"
    "routes.legs.steps.transitDetails.headsign,"
    "routes.legs.steps.transitDetails.stopCount"
)


class RouteClient:
    """Share the resolver and HTTP identity across turns to avoid rebuilding both per question."""

    def __init__(
        self,
        *,
        api_key: str,
        routes_url: str = ROUTES_URL,
        places_url: str = PLACES_SEARCH_URL,
        resolver: PlaceResolver | None = None,
        timeout_seconds: float = TIMEOUT_SECONDS,
        region_code: str = "HK",
        language_code: str = "zh-HK",
    ) -> None:
        self._api_key = api_key
        self._routes_url = routes_url
        self._timeout_seconds = timeout_seconds
        self._region_code = region_code
        self._language_code = language_code
        self._resolver = resolver if resolver is not None else PlaceResolver(
            api_key=api_key, search_url=places_url, timeout_seconds=timeout_seconds,
            region_code=region_code, language_code=language_code,
        )

    async def route(
        self, origin: str, destination: str,
        mode: str = DEFAULT_MODE, arrive_by: str = "",
        by: str = "", prefer: str = "", depart_after: str = "",
        local_places: Mapping[str, Place] | None = None,
    ) -> dict[str, Any]:
        """Resolve both endpoints without returning their coordinates. Separate unavailable
        lookups from a confirmed absence of routes. A local_places hit skips Google's text
        search, so that name never reaches Google.
        """
        chosen = str(mode or "").strip().upper()
        if chosen not in _MODES:
            chosen = DEFAULT_MODE
        try:
            return await self._route(
                origin, destination, chosen, arrive_by,
                by=by, prefer=prefer, depart_after=depart_after,
                local_places=local_places,
            )
        except Exception:
            # Degrade unexpected collaborator errors to unavailable so they cannot abort the
            # turn.
            log.exception("route failed for a resolved pair")
            return describe(origin, destination, chosen, None, reachable=False)

    async def _route(
        self, origin: str, destination: str, chosen: str, arrive_by: str,
        by: str = "", prefer: str = "", depart_after: str = "",
        local_places: Mapping[str, Place] | None = None,
    ) -> dict[str, Any]:
        async def resolve(text: str) -> PlaceResolution:
            # The household layer first: a casefolded name match
            # short-circuits Google Places — the name stays on the host. Logged
            # as a count-free line (never the name: it is household data).
            if local_places:
                place = local_places.get(text.strip().casefold())
                if place is not None:
                    log.info("route endpoint resolved from a saved place")
                    return PlaceResolution(status="ok", asked=text, place=place)
            return await self._resolver.resolve(text)

        origin_res, dest_res = await asyncio.gather(
            resolve(origin), resolve(destination),
        )
        # An unreadable endpoint makes the route unknown because no journey could be checked.
        if origin_res.status == "unavailable" or dest_res.status == "unavailable":
            return describe(origin, destination, chosen, None, reachable=False)
        # A place that resolved to nothing, or to several different places, is
        # `no_route` with the ambiguity in the note — never a guessed point
        # sent to Google.
        unresolved = _unresolved(origin_res, dest_res)
        if unresolved:
            return {
                "status": "no_route", "origin": origin, "destination": destination,
                "note": candidates_note(origin, destination, unresolved),
                **_candidate_fields(origin_res, dest_res),
            }
        # Handle unexpected resolver states explicitly so a new status cannot crash a turn.
        if origin_res.place is None or dest_res.place is None:
            return describe(origin, destination, chosen, None, reachable=False)
        journey = await self._compute(
            origin_res.place, dest_res.place, chosen, arrive_by,
            by=by, prefer=prefer, depart_after=depart_after,
        )
        if journey is _FAILED:
            return describe(origin, destination, chosen, None, reachable=False)
        result = describe(
            origin, destination, chosen,
            journey if isinstance(journey, Journey) else None, reachable=True,
        )
        # The typed dining bonus on the DESTINATION, when it carries any and the
        # route was found. Numbers, an enum and a boolean — not wrapped.
        if result["status"] == "ok":
            dining = dest_res.place.dining()
            if dining:
                result["destination_info"] = dining
        return result

    async def place_read(self, name: str) -> dict[str, Any]:
        """Return structured Google dining facts for one place, omitting coordinates. A resolved
        place may have no dining fields. Keep ambiguity, absence and lookup failure distinct.
        """
        try:
            res = await self._resolver.resolve(name)
        except Exception:
            log.exception("place_read resolve failed")
            return {"status": "unavailable"}
        if res.status == "ambiguous":
            return {"status": "ambiguous", "could_be": list(res.could_be)}
        if res.status == "not_found":
            return {"status": "not_found"}
        if res.status != "ok" or res.place is None:
            return {"status": "unavailable"}
        place = res.place
        out: dict[str, Any] = {
            "status": "ok", "name": place.name, "place_id": place.place_id,
        }
        if place.address:
            out["address"] = place.address
        # The typed dining fields (rating/price_level/open_now) — numbers, an
        # enum and a bool, not free text, so not `untrusted`-wrapped.
        # Empty for a bus stop or a street corner, which is honest.
        out.update(place.dining())
        return out

    async def locate(self, name: str) -> dict[str, Any]:
        """Resolve a single place for internal services. Keep its coordinates out of model
        responses.
        """
        try:
            res = await self._resolver.resolve(name)
        except Exception:
            log.exception("locate resolve failed")
            return {"status": "unavailable"}
        if res.status == "ambiguous":
            return {"status": "ambiguous", "could_be": list(res.could_be)}
        if res.status == "not_found":
            return {"status": "not_found"}
        if res.status != "ok" or res.place is None:
            return {"status": "unavailable"}
        place = res.place
        return {"status": "ok", "name": place.name, "lat": place.lat, "lng": place.lng}

    async def nearby_parking(
        self, *, lat: float, lng: float, radius_m: float | None = None,
    ) -> tuple[Any, ...] | None:
        """Return None for unavailable parking data and an empty tuple only after a successful
        search found nothing.
        """
        # Imported lazily: `parking.nearby` imports `routes.http`, which is
        # already partially imported here — a module-level import is a cycle.
        from ..parking.nearby import SEARCH_RADIUS_M, search_nearby
        try:
            return await search_nearby(
                api_key=self._api_key, lat=lat, lng=lng,
                radius_m=radius_m or SEARCH_RADIUS_M,
                timeout_seconds=self._timeout_seconds,
            )
        except Exception:
            log.exception("nearby_parking failed")
            return None

    async def _compute(
        self, origin: Place, destination: Place, mode: str, arrive_by: str,
        by: str = "", prefer: str = "", depart_after: str = "",
    ) -> Journey | object | None:
        """Reserve None for no route and _FAILED for a request that could not establish one."""
        body: dict[str, Any] = {
            "origin": _waypoint(origin),
            "destination": _waypoint(destination),
            "travelMode": mode,
            "languageCode": self._language_code,
            "regionCode": self._region_code,
        }
        # Limit times and preferences to transit because Google ignores arrival for other modes
        # and only accepts future departures. Omit unknown enums and malformed timestamps.
        if mode == "TRANSIT":
            prefs: dict[str, Any] = {}
            allowed = _TRANSIT_MODES.get(by.strip().lower())
            if allowed:
                prefs["allowedTravelModes"] = allowed
            preference = _ROUTING_PREFERENCES.get(prefer.strip().lower())
            if preference:
                prefs["routingPreference"] = preference
            if prefs:
                body["transitPreferences"] = prefs
            # Google forbids combining arrival and departure. Prefer arrival because it
            # specifies the more precise intent.
            arrive, depart = _rfc3339(arrive_by), _rfc3339(depart_after)
            if arrive:
                body["arrivalTime"] = arrive
            elif depart:
                body["departureTime"] = depart
        payload = await post_json(
            self._routes_url, api_key=self._api_key,
            field_mask=ROUTES_FIELD_MASK, body=body,
            timeout_seconds=self._timeout_seconds,
        )
        if payload is None:
            return _FAILED
        # Google returns `{}` (no `routes`) for a pair it cannot connect — that
        # is `no_route`, and `read_journey` maps it to None.
        return read_journey(payload)


# Keep failure distinct from None because only an answered query can establish no route.
_FAILED = object()


def _waypoint(place: Place) -> dict[str, Any]:
    return {"location": {"latLng": {"latitude": place.lat, "longitude": place.lng}}}


def _unresolved(
    origin: PlaceResolution, dest: PlaceResolution,
) -> list[tuple[str, str]]:
    """Describe unresolved endpoints for a targeted follow-up."""
    out: list[tuple[str, str]] = []
    for label, res in (("origin", origin), ("destination", dest)):
        if res.status == "not_found":
            out.append((label, f"no place found for «{res.asked}»"))
        elif res.status == "ambiguous":
            out.append((label, f"«{res.asked}» could be {', '.join(res.could_be)}"))
    return out


def _candidate_fields(
    origin: PlaceResolution, dest: PlaceResolution,
) -> dict[str, Any]:
    """Expose candidates separately so readers need not parse prose."""
    out: dict[str, Any] = {}
    for label, res in (("origin", origin), ("destination", dest)):
        if res.status == "ambiguous" and res.could_be:
            out[f"{label}_could_be"] = list(res.could_be)
    return out
