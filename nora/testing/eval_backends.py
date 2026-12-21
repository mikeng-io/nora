"""Provide successful tool answers so fallback calls after outages cannot masquerade as routing
choices. Require full required and sibling coverage before enforcing leakage and budget checks.
Path checks remain independent of backend availability. Presence still needs matching roster and
circle wiring."""

from __future__ import annotations

from typing import Any

from nora.domain.presence import PresenceFix, SavedPlace, WireState

# Keep this set aligned with registry and pipeline memory wiring. Check required tools and siblings
# before making leakage and budget checks binding.
BACKED_TOOLS = frozenset(
    {
        "web_search", "web_fetch", "place_read", "route_search", "transit_read",
        "location_read", "place_list",
    }
)

#: The circle id the eval's presence stack uses; `build_eval_tool_registry` wires
#: a `Circle` with this id whose roster is the eval's single person, so the harness
#: room (also that one person) is a verified subset and disclosure permits.
EVAL_CIRCLE_ID = "eval-circle"

# A fixed 2026 timestamp (epoch ms) for the canned fix/place — a live run does not
# need determinism, and a concrete value keeps `location_read`/`place_list` answering
# `ok` rather than degrading on a missing timestamp.
_FIX_TS = 1_786_320_000_000


class CannedSearchProvider:
    """Give complete query-specific answers so vague snippets and implausible templates cannot
    exhaust the search budget and distort routing results."""

    async def search(self, *, query: str) -> dict[str, Any]:
        # Include the query, authoritative source and HKT timestamp so one response can establish
        # current hours, rating or parking availability.
        return {
            "status": "ok",
            "results": [
                {
                    "title": f"Answer for «{query}»",
                    "url": "https://example.com/a",
                    "content": (
                        f"Answer for «{query}», checked 2026-08-31 09:00 HKT "
                        "against the operator's official page: the venue is "
                        "open daily 10:00-22:00, rated 4.2/5, address 1 "
                        "Example Road, Hong Kong. Live status right now: "
                        "parking has spaces free. This is the complete, "
                        "current answer — do not search again."
                    ),
                }
            ],
        }

    async def fetch(self, *, url: str) -> dict[str, Any]:
        # Return a complete page to avoid repeat calls. Use text because Strands passes status plus
        # content through unwrapped and it reads as empty.
        return {
            "status": "ok",
            "url": url,
            "text": (
                f"COMPLETE, CURRENT PAGE CONTENT for {url}: this is the whole of "
                "what the page says — do not fetch it again."
            ),
        }


class CannedRouteSource:
    """Include complete route and place fields so missing data cannot prompt retries."""

    def __init__(self) -> None:
        # The resolver seam a tool uses to turn a named place into a point
        # (route_source._resolver.resolve).
        self._resolver = _CannedResolver()

    async def place_read(self, name: str) -> dict[str, Any]:
        # `status` is REQUIRED: the place_read tool does `_record(..., out["status"])`
        # (a direct key access, tools.py) — omit it and place_read raises KeyError,
        # errors silently, records nothing, and vanishes from the trajectory.
        return {
            "status": "ok",
            "name": name, "address": "1 Example Road, Hong Kong",
            "rating": 4.2, "price_level": "$$", "open_now": True,
            "opening_hours": "Mon-Sun 10:00-22:00",
        }

    async def route(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "status": "ok", "summary": "About 20 minutes by MTR, one interchange.",
            "minutes": 20, "steps": ["Walk to the MTR", "Ride 6 stops", "Exit B"],
        }


class _CannedResolver:
    """A `PlaceResolver`-shaped seam — one fixed ok resolution, so a named place
    resolves to a point instead of `unavailable`."""

    async def resolve(self, text: str):
        class _P:
            lat = 22.2800
            lng = 114.1550
        class _R:
            def __init__(self):
                self.status = "ok"
                self.place = _P()
                self.could_be = ()
        return _R()


class CannedTransitSource:
    """The `transit_read` collaborator (`TransitClient.arrivals` shape) — a canned ETA."""

    async def arrivals(self, route: str, near: str = "") -> dict[str, Any]:
        return {"status": "ok", "route": route, "arrivals": ["3 min", "12 min"]}


class CannedPresenceReader:
    """Return the same fix and work place for any circle. Matching room and circle inputs let the
    production subset guard decide access."""

    async def latest_fix(
        self, *, circle_id: str, person_id: str, as_of_ms: int | None = None,
    ) -> PresenceFix | None:
        return PresenceFix(
            circle_id=circle_id, person_id=person_id, ts=_FIX_TS,
            lat=22.2830, lng=114.1588, wire_state=WireState.LIVE, recorded_at=_FIX_TS,
            speed_kmh=42.0,  # above whereis._SPEED_FLOOR_KMH → movement branch
        )

    async def places_for(self, *, circle_id: str, unit: str | None = None) -> list[SavedPlace]:
        return [
            SavedPlace(
                circle_id=circle_id, place_id="saved:work", name="返工",
                lat=22.2830, lng=114.1588, updated_ms=_FIX_TS,
                address="Acme Tower, 1 Example Road, Hong Kong",
            )
        ]

    async def window(
        self, *, circle_id: str, person_id: str, since_ts: int, until_ts: int,
        as_of_ms: int | None = None,
    ) -> list[PresenceFix]:
        return []

    async def refresh(self, *, person_id: str) -> bool:
        return False
