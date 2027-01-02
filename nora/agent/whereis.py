"""Ask Clearance who may be located before locating anybody. Refuse explicitly because omission
would imply an unknown position. Request a refresh by member ID only and fall back to the stored
fix. A fix may inform a local route but raw coordinates must never enter an outbound route query."""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo

from ..domain.clearance import Clearance
from ..domain.lineage import PRESENCE, ROW, Lineage, LineageEntry
from ..domain.models import PersonRef
from ..domain.ports import ReverseGeocoder
from ..domain.presence import PresenceFix, SavedPlace, haversine_distance_m, within_place
from ..memory import note_sources
from .room import Room, find_by_name, who_is_meant

log = logging.getLogger("nora.agent.whereis")


class PresenceReader(Protocol):
    """The one read `whereis` needs from the presence store. Narrow on purpose,
    the same `_PrunableStore` shape `nora.app.runtime` uses: `whereis` programs
    against «the latest fix for this member», not the whole store."""

    async def latest_fix(
        self, *, circle_id: str, person_id: str, as_of_ms: int | None = None,
    ) -> PresenceFix | None: ...

    async def places_for(self, *, circle_id: str, unit: str | None = None) -> list[SavedPlace]: ...

    async def window(
        self, *, circle_id: str, person_id: str, since_ts: int, until_ts: int,
        as_of_ms: int | None = None,
    ) -> list[PresenceFix]: ...


class LocationRefresher(Protocol):
    """Ask the collector for a fresh fix before reading the store."""

    async def refresh(self, *, person_id: str) -> bool: ...


@dataclass(frozen=True)
class Circle:
    """The people who share their positions with one another."""

    circle_id: str
    person_ids: frozenset[str]
    # The same members, RESOLVED, so a name can be matched against them.
    # A circle member who is not in the group can still be asked about.
    people: tuple[PersonRef, ...] = ()


def _dedupe(refs: tuple[PersonRef, ...]) -> tuple[PersonRef, ...]:
    """Keep the first occurrence in order because room and circle memberships overlap."""
    seen: set[str] = set()
    out: list[PersonRef] = []
    for ref in refs:
        if ref.person_id in seen:
            continue
        seen.add(ref.person_id)
        out.append(ref)
    return tuple(out)


# Require movement beyond the noise floor between recent fixes. Falling distance to a place
# establishes approach only, never a destination.
_MOVEMENT_WINDOW_MS = 15 * 60_000
_MOVEMENT_FLOOR_M = 150.0

# Below this, Life360's own reported speed is GPS jitter off a stationary or
# slow-walking phone, not a measurement worth relaying (below brisk-walking pace).
# Omitted, never rendered as `0`.
_SPEED_FLOOR_KMH = 3.0

# Life360 reports even stationary phones about every 30 minutes. After 45 minutes report only a last
# known position.
STALE_AFTER_MS = 45 * 60_000

# A phone that does not answer a ping costs the whole wait. Somebody known not to drive is still
# about where a fix this young says, and the answer gives its age.
_FRESH_MS = 3 * 60_000


def recorded_iso(ts_ms: int, zone: ZoneInfo) -> str:
    """Render RFC 3339 in household time so the model need not convert epoch milliseconds."""
    return datetime.fromtimestamp(ts_ms / 1000, tz=zone).isoformat(timespec="seconds")


def _fresh(fix: PresenceFix | None, now: int) -> bool:
    """Whether a stored fix answers without asking the phone."""
    return fix is not None and fix.is_driving is False and 0 <= now - fix.ts <= _FRESH_MS


def movement_view(
    fixes: list[PresenceFix], places: list[SavedPlace],
) -> dict[str, Any]:
    """`moving` / `towards` off the last two fixes in the window — pure,
    server-side, and empty when there is only one fix (one point has no
    direction; absence of the keys IS the honest «cannot tell»)."""
    if len(fixes) < 2:
        return {}
    prev, last = fixes[-2], fixes[-1]
    moved = haversine_distance_m(prev.lat, prev.lng, last.lat, last.lng)
    out: dict[str, Any] = {"moving": moved > _MOVEMENT_FLOOR_M}
    if not out["moving"]:
        return out
    best_name, best_closed = None, _MOVEMENT_FLOOR_M
    for place in places:
        closed = (
            haversine_distance_m(prev.lat, prev.lng, place.lat, place.lng)
            - haversine_distance_m(last.lat, last.lng, place.lat, place.lng)
        )
        if closed > best_closed:
            best_name, best_closed = place.name, closed
    if best_name is not None:
        out["towards"] = best_name
    return out


async def resolvable_places(
    *, clearance: Clearance | None, circles: tuple[Circle, ...], presence: PresenceReader,
    unit: str | None = None,
) -> tuple[SavedPlace, ...] | None:
    """Return () where they may not be named, so guarded names look unsaved. None means that the
    places, or who may hear of them, could not be read."""
    if clearance is None:
        return None
    try:
        out: list[SavedPlace] = []
        for circle in circles:
            if not names_places(clearance, circle):
                if clearance.location_unread:
                    return None
                continue
            out.extend(await presence.places_for(circle_id=circle.circle_id, unit=unit))
        return tuple(out)
    except Exception:
        log.exception("resolvable_places failed — cannot say whether names exist")
        return None


def names_places(clearance: Clearance, circle: Circle) -> bool:
    """Whether the places that `circle` saved may be named. They were given to the unit, by people
    who say where they are only where location is on; one's own are always one's own to hear."""
    return clearance.oneself in circle.person_ids or (
        clearance.located != () and clearance.permits(None, origin=None, source="presence_places"))


def circles_from_persons(persons: Any) -> tuple[Circle, ...]:
    """Group records using the collector's membership mapping. Sort by circle ID for stable order
    across restarts. An empty roster makes the tool unavailable without blocking startup."""
    by_circle: dict[str, set[str]] = {}
    for membership in persons.life360:
        if membership.circle_id is None:
            continue
        by_circle.setdefault(membership.circle_id, set()).add(membership.person_id)
    return tuple(
        Circle(
            circle_id=circle_id,
            person_ids=frozenset(person_ids),
            people=tuple(
                ref for pid in sorted(person_ids)
                if (ref := persons.by_person.get(pid)) is not None
            ),
        )
        for circle_id, person_ids in sorted(by_circle.items())
    )


def may_locate(clearance: Clearance) -> bool:
    """Whether anybody's whereabouts may be told to these readers at all."""
    return clearance.located is None or any(clearance.located) or clearance.oneself is not None


def presence_refusal(clearance: Clearance | None) -> Literal["unread", "off"] | None:
    """Why nobody may be located in front of these readers, or None where somebody may be."""
    if clearance is not None and may_locate(clearance):
        return None
    return "unread" if clearance is None or clearance.location_unread else "off"


def asked_about(
    name: str, circle: Sequence[PersonRef], here: Sequence[PersonRef], clearance: Clearance,
) -> tuple[PersonRef, ...]:
    """Whom `name` means of a circle and a room. A part of a name finds nobody absent whom these
    readers may not locate: the answer would tell them the rest of it."""
    located = (ref for ref in circle if clearance.locates((ref.person_id,)))
    return _dedupe(find_by_name((*circle, *here), name) or who_is_meant((*located, *here), name))


def note_whereabouts(*people: str) -> None:
    """Say of an answer that it rests on where `people` are or were. It is from no one group: a
    position is told in each in which they share it."""
    note_sources(Lineage.of({ROW: (LineageEntry(PRESENCE, person) for person in people)}))


def count_refusal(metrics: Any, tool: str, reason: str | None) -> None:
    if metrics is not None:
        metrics.inc("nora_presence_disclosure_refusals_total", reason=reason)
    log.warning("%s told of nobody's whereabouts: %s", tool, reason)


def _ok_note(*, place: bool, moving: bool) -> str:
    """Include place and movement guidance only when the corresponding fields are present."""
    parts = [
        "Say how old this reading is (age_seconds), since without the age a "
        "position sounds like right now."
    ]
    if place:
        parts.append("Call the spot by `place`, the household's own name for it.")
    parts.append(
        "Never write lat/lng in a message or a record: pass them to place_read for a "
        "street address, and route from that address to a saved place for a travel time."
    )
    if moving:
        parts.append(
            "driving, moving, towards and speed_kmh are measured movement: say "
            "what they show, and never promise where or when they will arrive."
        )
    return " ".join(parts)


class Whereis:
    """Resolve a person within the authorized audience and return the latest fix with its age."""

    def __init__(
        self,
        *,
        room: Room,
        circle: Circle,
        presence: PresenceReader,
        zone: ZoneInfo,
        unit: str | None = None,
        refresher: LocationRefresher | None = None,
        geocoder: ReverseGeocoder | None = None,
        clearance: Clearance | None,
        metrics: Any = None,
        as_of: bool = False,
    ) -> None:
        self._clearance = clearance
        # Read the store as of `now`: only fixes taken and recorded by then (a replayed pass).
        self._as_of = as_of
        self._room = room
        self._circle = circle
        self._presence = presence
        self._zone = zone
        self._unit = unit
        # Ask for a fresh reading before consulting the store. None leaves only the stored fix.
        self._refresher = refresher
        # Accepted but not used by `locate`: the answer carries no address, a
        # street address is the `place_read` tool's job.
        self._geocoder = geocoder
        self._metrics = metrics

    def _unlocated(self, ref: PersonRef) -> dict[str, Any]:
        return self._unavailable(
            f"I have no recorded location for {ref.name}. Say you can't see "
            "where they are right now, and do not guess or make up a place.",
            person=ref.name,
        )

    def _bound(self, now: int) -> dict[str, int]:
        return {"as_of_ms": now} if self._as_of else {}

    async def _latest(self, ref: PersonRef, now: int) -> PresenceFix | None:
        try:
            return await self._presence.latest_fix(
                circle_id=self._circle.circle_id, person_id=ref.person_id, **self._bound(now),
            )
        except Exception:
            # A failed read cannot establish an empty position.
            log.exception("whereis read failed for %s", ref.person_id)
            return None

    async def locate(self, person: str, *, now_ms: int | None = None) -> dict[str, Any]:
        """Return a recorded position with age or an explicit reason it cannot be disclosed. Contain
        reader failures."""
        now = now_ms if now_ms is not None else int(time.time() * 1000)
        view = await self._room.scope()
        clearance = self._clearance
        # Who may hear comes before any name.
        refusal = presence_refusal(clearance)
        if clearance is None or refusal is not None:
            count_refusal(self._metrics, "location_read", refusal)
            return self._unavailable(
                "I can't confirm who is in this conversation right now, so I can't say "
                "where anyone is. Say you couldn't check, without guessing or "
                "blaming anyone's sharing settings."
            ) if refusal == "unread" else {
                "status": "refused",
                "note": "I can't share where people are in this conversation: location is off "
                        "here, or nobody I know here shares it. Say so in one clause "
                        "and do not hint at the location.",
            }
        # The room gates the audience. Search both the circle and room so absent circle members
        # resolve and known outsiders get a missing-location answer instead of an unknown-person
        # answer.
        matches = asked_about(person, self._circle.people, view.people, clearance)
        if not matches:
            return {
                "status": "not_found",
                "note": "Nobody in this conversation goes by that. Say you're not "
                        "sure who they mean, and do not guess.",
            }
        if len(matches) > 1:
            return {
                "status": "ambiguous",
                "could_be": [p.name for p in matches],
                "note": "More than one person here goes by that. Ask which one.",
            }
        ref = matches[0]
        if not clearance.locates((ref.person_id,)):
            return self._unlocated(ref)  # as of somebody without any position
        # Refresh only after disclosure and subject checks so an unauthorized query cannot trigger a
        # ping. Read the store afterward to include any new fix.
        fix = await self._latest(ref, now)
        refreshed = False
        if self._refresher is not None and not _fresh(fix, now):
            refreshed = await self._refresher.refresh(person_id=ref.person_id)
            fix = await self._latest(ref, now)
        if fix is None:
            return self._unlocated(ref)
        note_whereabouts(ref.person_id)
        age_seconds = max(0, (now - fix.ts) // 1000)
        # The household's own name for the spot, when the fix sits inside a saved
        # place's geofence: «喺屋企» is the answer a person wants.
        place_name: str | None = None
        movement: dict[str, Any] = {}
        try:
            places = await self._presence.places_for(
                circle_id=self._circle.circle_id, unit=self._unit,
            ) if names_places(clearance, self._circle) else []
            for saved in places:
                if within_place(fix.lat, fix.lng, saved):
                    place_name = saved.name
                    break
            # The movement read: measured off the recent fix history, and only
            # when NOT inside a saved place. «At Home» and «moving» cannot both
            # be the headline, and containment wins.
            if place_name is None:
                recent = await self._presence.window(
                    circle_id=self._circle.circle_id, person_id=ref.person_id,
                    since_ts=now - _MOVEMENT_WINDOW_MS, until_ts=now, **self._bound(now),
                )
                movement = movement_view(recent, places)
        except Exception:
            log.exception("whereis derivation read failed — answering without it")
        if fix.is_driving:
            movement["driving"] = True
        # The record's EDGE (see `STALE_AFTER_MS`): past it, this is the last
        # position anything recorded, not a position. Say what the model is
        # reading, because `age_seconds` alone reads as «still there».
        stale: dict[str, Any] = {}
        if now - fix.ts > STALE_AFTER_MS:
            tried = (
                " and a live refresh just now got no answer"
                if self._refresher is not None and not refreshed else ""
            )
            stale = {
                "stale": True,
                "note": (
                    f"This is the LAST RECORDED position, from {recorded_iso(fix.ts, self._zone)}: "
                    f"location tracking has recorded nothing for {ref.name} since"
                    f"{tried}. Where they went after that is unknown; it is not "
                    "where they are now. Say when it is from; do not say they are "
                    "still there."
                ),
            }
        # Life360 reports speed for one fix, so it needs no movement window. Suppressed inside a
        # saved place, where GPS jitter clears the floor and «at Home» is the better answer.
        if (
            place_name is None
            and fix.speed_kmh is not None
            and fix.speed_kmh > _SPEED_FLOOR_KMH
        ):
            movement["speed_kmh"] = round(fix.speed_kmh, 1)
        # Keep raw addresses and reverse geocoding out of position reads.
        return {
            "status": "ok",
            "person": ref.name,
            # The AGE is part of every answer (position is not intent). A stale
            # fix is honest and better than `unavailable`; the model is told how
            # old it is so it can say «20 分鐘前».
            "age_seconds": int(age_seconds),
            "recorded_iso": recorded_iso(fix.ts, self._zone),
            "wire_state": fix.wire_state.value,
            # Pass coordinates to place_read for address resolution while keeping them out of
            # replies.
            **({"place": place_name} if place_name else {}),
            "lat": fix.lat,
            "lng": fix.lng,
            **movement,
            **stale,
            # Lead with the stale warning because it changes how the rest of the reading should be
            # interpreted.
            "note": " ".join(filter(None, (
                stale.get("note"),
                _ok_note(place=place_name is not None, moving=bool(movement)),
            ))),
        }

    def _unavailable(self, note: str, **extra: Any) -> dict[str, Any]:
        return {"status": "unavailable", "note": note, **extra}
