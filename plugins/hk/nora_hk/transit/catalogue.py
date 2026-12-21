"""Identify operators from published catalogues before fetching arrivals because MTR can return
identical responses for unknown routes and real routes outside service hours. Its status fields
are marked Deprecated in MTR's Data Dictionary v1.19.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import aiohttp

log = logging.getLogger("nora.transit")

KMB = "KMB"
MTR = "MTR"

# Refresh every six hours to limit staleness without repeatedly downloading slow-changing
# catalogues.
CATALOGUE_TTL_SECONDS = 6 * 3600


@dataclass(frozen=True)
class RouteFacts:
    """With complete=False, an unread catalogue may still list the route, so callers cannot rule
    it out.
    """

    route: str
    kmb_service_type: str | None = None
    # `lineRef` -> where that direction is heading, e.g. `K73_YLW` -> Yuen Long West.
    mtr_directions: Mapping[str, str] = field(default_factory=dict)
    complete: bool = True

    @property
    def operators(self) -> tuple[str, ...]:
        found = []
        if self.kmb_service_type is not None:
            found.append(KMB)
        if self.mtr_directions:
            found.append(MTR)
        return tuple(found)


def parse_kmb_routes(payload: Any) -> dict[str, str]:
    """Select the lowest available service type to prefer normal departures without downloading
    every variant.
    """
    out: dict[str, str] = {}
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        route = row.get("route")
        service = row.get("service_type")
        if not isinstance(route, str) or not route:
            continue
        # A STRING in the route list and an int in an ETA row — that divergence
        # is on the wire. Compared as an int so "10" sorts after "9".
        text = str(service) if service is not None else "1"
        known = out.get(route)
        if known is None or _as_int(text, 99) < _as_int(known, 99):
            out[route] = text
    return out


def parse_mtr_routes(text: str) -> dict[str, dict[str, str]]:
    """Keep a circular route's full name because its intermediate destination alone
    misrepresents the service.
    """
    out: dict[str, dict[str, str]] = {}
    try:
        # Strip the UTF-8 BOM before CSV parsing because it would silently change the first
        # column name and break every lookup.
        rows = list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))
    except (csv.Error, ValueError):
        log.warning("mtr route csv did not parse")
        return out
    for row in rows:
        route = (row.get("ROUTE_ID") or "").strip()
        name = (row.get("ROUTE_NAME_ENG") or "").strip()
        if not route:
            continue
        circular = (row.get("IS_CIRCULAR") or "").strip() == "1"
        head, _, tail = name.partition(" to ")
        directions = out.setdefault(route, {})
        for column, towards in (("LINE_UP", tail), ("LINE_DOWN", head)):
            line_ref = (row.get(column) or "").strip()
            if not line_ref:
                continue
            directions[line_ref] = name if (circular or not tail) else towards.strip()
    return {route: lines for route, lines in out.items() if lines}


def _as_int(text: str, default: int) -> int:
    try:
        return int(text)
    except (TypeError, ValueError):
        return default


class RouteCatalogue:
    """Share a refresh lock across callers so simultaneous questions cannot duplicate catalogue
    downloads.
    """

    def __init__(
        self,
        *,
        kmb_routes_url: str,
        mtr_routes_url: str,
        timeout_seconds: float,
        ttl_seconds: float = CATALOGUE_TTL_SECONDS,
    ) -> None:
        self._kmb_routes_url = kmb_routes_url
        self._mtr_routes_url = mtr_routes_url
        self._timeout_seconds = timeout_seconds
        self._ttl_seconds = ttl_seconds
        self._lock = asyncio.Lock()
        self._kmb: dict[str, str] | None = None
        self._mtr: dict[str, dict[str, str]] | None = None
        self._fetched_at = 0.0

    async def lookup(self, route: str) -> RouteFacts:
        """What is known about `route_search`, refreshing both catalogues if stale."""
        async with self._lock:
            if self._stale():
                await self._refresh()
        kmb = self._kmb
        mtr = self._mtr
        return RouteFacts(
            route=route,
            kmb_service_type=(kmb or {}).get(route),
            mtr_directions=(mtr or {}).get(route, {}),
            # Treat never-loaded catalogues as unknown because absence requires checking both
            # operators.
            complete=kmb is not None and mtr is not None,
        )

    def _stale(self) -> bool:
        if self._kmb is None or self._mtr is None:
            return True
        return (time.monotonic() - self._fetched_at) > self._ttl_seconds

    async def _refresh(self) -> None:
        """Both catalogues at once. A failure leaves the previous value in place."""
        kmb, mtr = await asyncio.gather(
            self._fetch_kmb(), self._fetch_mtr(),
        )
        if kmb is not None:
            self._kmb = kmb
        if mtr is not None:
            self._mtr = mtr
        if self._kmb is not None and self._mtr is not None:
            self._fetched_at = time.monotonic()

    async def _fetch_kmb(self) -> dict[str, str] | None:
        body = await get_text(self._kmb_routes_url, self._timeout_seconds)
        if body is None:
            return None
        # Decode the body independently of content type because a proxy can relabel valid JSON
        # as plain text.
        try:
            payload = json.loads(body)
        except ValueError:
            log.warning("transit catalogue %s did not return JSON", self._kmb_routes_url)
            return None
        return parse_kmb_routes(payload) or None

    async def _fetch_mtr(self) -> dict[str, dict[str, str]] | None:
        body = await get_text(self._mtr_routes_url, self._timeout_seconds)
        if body is None:
            return None
        return parse_mtr_routes(body) or None


async def get_text(
    url: str, timeout_seconds: float, payload: Any | None = None,
) -> str | None:
    """Issue an isolated request for infrequent lookups across distinct hosts. Failure returns
    None.
    """
    try:
        timeout_config = aiohttp.ClientTimeout(total=timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout_config) as session:
            request = (
                session.get(url) if payload is None
                else session.post(url, json=payload)
            )
            async with request as response:
                if response.status != 200:
                    log.warning("transit %s answered %s", url, response.status)
                    return None
                return await response.text()
    except Exception as exc:                                        # noqa: BLE001
        # Convert unexpected client failures to unavailable because an optional transit lookup
        # must not abort the turn.
        log.warning("transit %s unreachable: %s", url, exc)
        return None
