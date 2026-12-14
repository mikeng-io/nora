"""Look up operators to spare the model a guess. Fetch catalogues and independent arrivals
concurrently because the tool runner cannot parallelize requests inside one call. A transport
failure says nothing about the route.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from typing import Any

from .arrivals import Answer, describe, read_kmb, read_mtr
from .catalogue import KMB, MTR, RouteCatalogue, RouteFacts, get_text
from .places import PlaceResolution, StopDirectory, normalise_place, resolve_place

log = logging.getLogger("nora.transit")

KMB_BASE_URL = "https://data.etabus.gov.hk"
MTR_SCHEDULE_URL = "https://rt.data.gov.hk/v1/transport/mtr/bus/getSchedule"
MTR_ROUTES_URL = "https://opendata.mtr.com.hk/data/mtr_bus_routes.csv"
MTR_STOPS_URL = "https://opendata.mtr.com.hk/data/mtr_bus_stops.csv"

# Bound per-stop requests because a diffuse match can fan out across an entire route.
MAX_STOP_ETA_CALLS = 4

# Cap total lookup time to reserve the rest of the turn for the reply.
TIMEOUT_SECONDS = 8.0

# EVERY route number on both networks, and nothing else. This is also the only
# thing standing between a model-supplied string and a URL path — `transit_read` takes
# one model-invented argument, and `../../` in it must never become a request.
_ROUTE = re.compile(r"[A-Z0-9]{1,7}")


class TransitClient:
    """Share the client across turns because rebuilding its route catalogues per question would
    repeat large downloads.
    """

    def __init__(
        self,
        *,
        kmb_base_url: str = KMB_BASE_URL,
        mtr_schedule_url: str = MTR_SCHEDULE_URL,
        mtr_routes_url: str = MTR_ROUTES_URL,
        mtr_stops_url: str = MTR_STOPS_URL,
        timeout_seconds: float = TIMEOUT_SECONDS,
    ) -> None:
        self._kmb_base_url = kmb_base_url.rstrip("/")
        self._mtr_schedule_url = mtr_schedule_url
        self._timeout_seconds = timeout_seconds
        self._catalogue = RouteCatalogue(
            kmb_routes_url=f"{self._kmb_base_url}/v1/transport/kmb/route/",
            mtr_routes_url=mtr_routes_url,
            timeout_seconds=timeout_seconds,
        )
        self._stops = StopDirectory(
            kmb_stops_url=f"{self._kmb_base_url}/v1/transport/kmb/stop",
            mtr_stops_url=mtr_stops_url,
            timeout_seconds=timeout_seconds,
        )

    async def arrivals(self, route: str, near: str = "") -> dict[str, Any]:
        """Resolve a requested place to the operator's own stops before reading arrivals because
        origin times can mislead someone waiting downstream.
        """
        cleaned = str(route or "").strip().upper()
        if not _ROUTE.fullmatch(cleaned):
            # Omit invalid route input because reflecting arbitrary text would present it as a
            # verified route.
            return describe("", True, (), ())
        facts = await self._catalogue.lookup(cleaned)
        place = str(near or "")
        resolution: PlaceResolution | None = None
        if facts.operators and normalise_place(place):
            resolution = await self._resolve(facts, place)
        if resolution is not None and resolution.status == "ok":
            answers = await self._ask_at(facts, resolution)
        else:
            answers = await self._ask(facts)
        return describe(cleaned, facts.complete, facts.operators, answers, resolution)

    async def _resolve(self, facts: RouteFacts, place: str) -> PlaceResolution:
        """Resolve against the stop directory and both KMB directions where applicable."""
        (kmb_stops, mtr_stops), route_stop_ids = await asyncio.gather(
            self._stops.stops(),
            self._kmb_route_stop_ids(facts),
        )
        return resolve_place(
            place, route=facts.route,
            kmb_stops=kmb_stops, mtr_stops=mtr_stops,
            kmb_route_stop_ids=route_stop_ids,
            kmb_runs_route=facts.kmb_service_type is not None,
            mtr_runs_route=bool(facts.mtr_directions),
        )

    async def _kmb_route_stop_ids(self, facts: RouteFacts) -> frozenset[str] | None:
        """Return None if either direction is unreadable to avoid falsely excluding stops."""
        if facts.kmb_service_type is None:
            return None
        bounds = await asyncio.gather(*(
            self._kmb_route_stop_bound(facts.route, bound, facts.kmb_service_type)
            for bound in ("outbound", "inbound")
        ))
        if any(b is None for b in bounds):
            return None
        return frozenset(stop for bound in bounds if bound for stop in bound)

    async def _kmb_route_stop_bound(
        self, route: str, bound: str, service_type: str,
    ) -> tuple[str, ...] | None:
        url = (f"{self._kmb_base_url}/v1/transport/kmb/route-stop/"
               f"{route}/{bound}/{service_type}")
        payload = _json(await get_text(url, self._timeout_seconds), url)
        if not isinstance(payload, dict):
            return None
        rows = payload.get("data")
        if not isinstance(rows, list):
            return None
        return tuple(
            row["stop"] for row in rows
            if isinstance(row, dict) and isinstance(row.get("stop"), str)
        )

    async def _ask_at(
        self, facts: RouteFacts, resolution: PlaceResolution,
    ) -> tuple[Answer, ...]:
        """Ask only the serving operator because stop ids belong to its own network."""
        pending = []
        if resolution.kmb_stop_ids and facts.kmb_service_type is not None:
            pending.append(self._kmb_at(
                facts.route, facts.kmb_service_type,
                resolution.kmb_stop_ids[:MAX_STOP_ETA_CALLS],
            ))
        if resolution.mtr_stop_ids and facts.mtr_directions:
            pending.append(self._mtr_at(
                facts.route, facts.mtr_directions,
                frozenset(resolution.mtr_stop_ids),
            ))
        if not pending:
            return ()
        return tuple(await asyncio.gather(*pending))

    async def _kmb_at(
        self, route: str, service_type: str, stop_ids: tuple[str, ...],
    ) -> Answer:
        """Use stop-specific ETAs so each direction selects its own pole."""
        payloads = await asyncio.gather(*(
            self._kmb_stop_eta(stop_id, route, service_type) for stop_id in stop_ids
        ))
        readable = [p for p in payloads if isinstance(p, dict)]
        if not readable:
            return Answer(operator=KMB, reachable=False)
        merged: dict[str, Any] = dict(readable[0])
        merged["data"] = [
            row for payload in readable
            for row in (payload.get("data") or [])
        ]
        return read_kmb(merged)

    async def _kmb_stop_eta(
        self, stop_id: str, route: str, service_type: str,
    ) -> Any | None:
        url = (f"{self._kmb_base_url}/v1/transport/kmb/eta/"
               f"{stop_id}/{route}/{service_type}")
        return _json(await get_text(url, self._timeout_seconds), url)

    async def _mtr_at(
        self, route: str, towards: Mapping[str, str], at_stops: frozenset[str],
    ) -> Answer:
        body = await get_text(
            self._mtr_schedule_url, self._timeout_seconds,
            payload={"language": "en", "routeName": route},
        )
        payload = _json(body, self._mtr_schedule_url)
        if payload is None:
            return Answer(operator=MTR, reachable=False)
        return read_mtr(payload, towards, at_stops)

    async def _ask(self, facts: RouteFacts) -> tuple[Answer, ...]:
        """Every operator that lists this route, asked at the same time."""
        pending = []
        if facts.kmb_service_type is not None:
            pending.append(self._kmb(facts.route, facts.kmb_service_type))
        if facts.mtr_directions:
            pending.append(self._mtr(facts.route, facts.mtr_directions))
        if not pending:
            return ()
        return tuple(await asyncio.gather(*pending))

    async def _kmb(self, route: str, service_type: str) -> Answer:
        url = f"{self._kmb_base_url}/v1/transport/kmb/route-eta/{route}/{service_type}"
        payload = _json(await get_text(url, self._timeout_seconds), url)
        if payload is None:
            return Answer(operator=KMB, reachable=False)
        return read_kmb(payload)

    async def _mtr(self, route: str, towards: Mapping[str, str]) -> Answer:
        # Request English for consistency with the other source labels in the same response.
        body = await get_text(
            self._mtr_schedule_url, self._timeout_seconds,
            payload={"language": "en", "routeName": route},
        )
        payload = _json(body, self._mtr_schedule_url)
        if payload is None:
            return Answer(operator=MTR, reachable=False)
        return read_mtr(payload, towards)


def _json(body: str | None, url: str) -> Any | None:
    if body is None:
        return None
    try:
        return json.loads(body)
    except ValueError:
        log.warning("transit %s did not return JSON", url)
        return None
