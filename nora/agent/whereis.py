"""Check room disclosure separately from locating a subject. Refuse explicitly because omission
would imply an unknown position. Request a refresh by member ID only and fall back to the stored
fix. A fix may inform a local route but raw coordinates must never enter an outbound route query."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo

from ..domain.models import PersonRef
from ..domain.ports import ReverseGeocoder
from ..domain.presence import PresenceFix, SavedPlace, haversine_distance_m
from .room import Room, RoomView, find_by_name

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
    """Require the conversation roster to be a subset of the circle before disclosure."""

    circle_id: str
    person_ids: frozenset[str]
    # The same members, RESOLVED, so a name can be matched against them.
    # `person_ids` answers "may this room be told?"; this answers "who did they
    # mean?". A circle member who is not in the group can still be asked about.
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
_TZ = ZoneInfo("Asia/Hong_Kong")


def recorded_iso(ts_ms: int) -> str:
    """Render RFC 3339 in household time so the model need not convert epoch milliseconds."""
    return datetime.fromtimestamp(ts_ms / 1000, tz=_TZ).isoformat(timespec="seconds")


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


def _within_place(lat: float, lng: float, place: SavedPlace) -> bool:
    """Use server-side geofence distance and reject places without a radius."""
    if place.radius_m is None or place.radius_m <= 0:
        return False
    return haversine_distance_m(lat, lng, place.lat, place.lng) <= place.radius_m


async def resolvable_places(
    *, room: Room, circles: tuple[Circle, ...], presence: PresenceReader,
    unit: str | None = None,
    location_trusted: bool = False,
    content_checks: bool = True,
) -> tuple[SavedPlace, ...] | None:
    """Return () on audience doubt so guarded names look unsaved. None means the read failed. Apply
    the same trust switch as location reads without waiving degraded roster checks."""
    try:
        view = await room.scope()
        unnamed_blocks = content_checks and view.unnamed > 0 and not location_trusted
        if not view.available or view.degraded or unnamed_blocks:
            return ()
        room_ids = frozenset(p.person_id for p in view.people)
        out: list[SavedPlace] = []
        for circle in circles:
            if not content_checks or location_trusted or DisclosureGuard(circle).permits(room_ids):
                out.extend(await presence.places_for(circle_id=circle.circle_id, unit=unit))
        return tuple(out)
    except Exception:
        log.exception("resolvable_places failed — cannot say whether names exist")
        return None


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


class DisclosureGuard:
    """Verify room membership against the circle and reject empty or unknown audiences."""

    def __init__(self, circle: Circle) -> None:
        self._circle = circle

    def permits(self, room_person_ids: frozenset[str]) -> bool:
        if not self._circle.person_ids:
            return False
        if not room_person_ids:
            # An empty set passes every subset comparison even when no account was resolved.
            return False
        return room_person_ids <= self._circle.person_ids


#: What `presence_audience` says about one room and one circle.
PresenceAudience = Literal["ok", "unavailable", "unnamed", "not_subset"]


def presence_audience(
    view: RoomView, circle: Circle, *, location_trusted: bool,
    content_checks: bool = True,
) -> PresenceAudience:
    """Apply the same audience decision to derived routines and place history."""
    if not view.available or view.degraded:
        return "unavailable"
    if content_checks and view.unnamed > 0 and not location_trusted:
        return "unnamed"
    room_person_ids = frozenset(p.person_id for p in view.people)
    if content_checks and not (
        location_trusted or DisclosureGuard(circle).permits(room_person_ids)
    ):
        return "not_subset"
    return "ok"


def check_disclosure_invariant(
    *,
    circle: Circle,
    group_person_ids: frozenset[str],
    metrics: Any = None,
    platform: str = "",
    conversation: str = "",
) -> bool:
    """Publish the startup subset check for untrusted groups. Keep the per-call guard authoritative
    because a person-ID subset misses unmapped accounts."""
    ok = bool(group_person_ids) and group_person_ids <= circle.person_ids
    if metrics is not None:
        metrics.gauge(
            "nora_presence_circle_subset_ok", 1.0 if ok else 0.0,
            circle=circle.circle_id, platform=platform, conversation=conversation,
        )
    if not ok:
        outside = sorted(group_person_ids - circle.person_ids)
        log.error(
            "R-21 disclosure invariant FAILED: group is not a subset of circle %s; "
            "%d person(s) in the group are outside the circle — whereis must refuse "
            "until this is reconciled",
            circle.circle_id,
            len(outside),
        )
    return ok


def _ok_note(*, place: bool, moving: bool, content_checks: bool = True) -> str:
    """Include place and movement guidance only when the corresponding fields are present."""
    parts = [
        "Say how old this reading is (age_seconds), since without the age a "
        "position sounds like right now."
    ]
    if place:
        parts.append("Call the spot by `place`, the household's own name for it.")
    if content_checks:
        parts.append(
            "Never read lat/lng aloud: pass them to place_read for a street "
            "address, and route from that address to a saved place for a travel time."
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
        unit: str | None = None,
        refresher: LocationRefresher | None = None,
        geocoder: ReverseGeocoder | None = None,
        location_trusted: bool = False,
        metrics: Any = None,
        content_checks: bool = True,
        as_of: bool = False,
    ) -> None:
        self._content_checks = content_checks
        # Read the store as of `now`: only fixes taken and recorded by then (a replayed pass).
        self._as_of = as_of
        self._room = room
        self._circle = circle
        self._presence = presence
        self._unit = unit
        # Ask for a fresh reading before consulting the store. None leaves only the stored fix.
        self._refresher = refresher
        # Accepted but not used by `locate`: the answer carries no address, a
        # street address is the `place_read` tool's job.
        self._geocoder = geocoder
        self._guard = DisclosureGuard(circle)
        # Room trust waives subset and unnamed-account checks together. A roster read failure still
        # cannot establish an audience.
        self._location_trusted = location_trusted
        self._metrics = metrics

    def _bound(self, now: int) -> dict[str, int]:
        return {"as_of_ms": now} if self._as_of else {}

    async def locate(self, person: str, *, now_ms: int | None = None) -> dict[str, Any]:
        """Return a recorded position with age or an explicit reason it cannot be disclosed. Contain
        reader failures."""
        now = now_ms if now_ms is not None else int(time.time() * 1000)
        view = await self._room.scope()
        if not view.available:
            return self._unavailable(
                "I can't work out who is in this group right now, so I can't say "
                "where anyone is. Say so rather than guessing."
            )
        # Check the whole audience before resolving names because one outsider can preclude every
        # disclosure.
        room_person_ids = frozenset(p.person_id for p in view.people)
        # Trust covers permanently unidentifiable sealed senders but cannot replace a missing
        # roster.
        subset_ok = (
            not self._content_checks
            or self._location_trusted
            or self._guard.permits(room_person_ids)
        )
        unnamed_blocks = self._content_checks and view.unnamed > 0 and not self._location_trusted
        # A degraded roster is an unavailable read even in a trusted room, never a policy refusal.
        if view.degraded:
            if self._metrics is not None:
                self._metrics.inc(
                    "nora_presence_disclosure_refusals_total", reason="degraded"
                )
            log.warning(
                "whereis could not verify the room (degraded): circle=%s "
                "location_trusted=%s", self._circle.circle_id, self._location_trusted,
            )
            return self._unavailable(
                "I can't confirm who is in this group right now, so I can't say "
                "where anyone is. Say you couldn't check, without guessing or "
                "blaming anyone's sharing settings."
            )
        if unnamed_blocks or not subset_ok:
            # WHICH condition fired, so a refusal is diagnosable from the trace/metric.
            reason = "unnamed" if unnamed_blocks else "not_subset"
            if self._metrics is not None:
                self._metrics.inc(
                    "nora_presence_disclosure_refusals_total", reason=reason
                )
            log.warning(
                "whereis refused (%s): circle=%s unnamed=%d subset_ok=%s "
                "location_trusted=%s",
                reason, self._circle.circle_id, view.unnamed,
                subset_ok, self._location_trusted,
            )
            return {
                "status": "refused",
                "note": "I can't share where people are in this conversation: "
                        "someone here is outside the location-sharing circle, or I "
                        "can't confirm who is here. Say so in one clause and do not "
                        "hint at the location.",
            }
        # Count waivers separately so zero refusals cannot hide the use of room trust.
        if self._content_checks and view.unnamed > 0 and self._location_trusted:
            if self._metrics is not None:
                self._metrics.inc(
                    "nora_presence_disclosure_waived_total", reason="unnamed"
                )
            log.warning(
                "whereis disclosed into a location-trusted room holding %d unmapped "
                "account(s) (DEC-79 waiver): circle=%s — `nora persons pending` "
                "cannot see accounts that have never spoken",
                view.unnamed, self._circle.circle_id,
            )
        # The room gates the audience. Search both the circle and room so absent circle members
        # resolve and known outsiders get a missing-location answer instead of an unknown-person
        # answer.
        matches = _dedupe(find_by_name(self._circle.people, person) + view.find(person))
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
        # Refresh only after disclosure and subject checks so an unauthorized query cannot trigger a
        # ping. Read the store afterward to include any new fix.
        refreshed = False
        if self._refresher is not None:
            refreshed = await self._refresher.refresh(person_id=ref.person_id)
        try:
            fix = await self._presence.latest_fix(
                circle_id=self._circle.circle_id, person_id=ref.person_id, **self._bound(now),
            )
        except Exception:
            # A failed read cannot establish an empty position.
            log.exception("whereis read failed for %s", ref.person_id)
            fix = None
        if fix is None:
            return self._unavailable(
                f"I have no recorded location for {ref.name}. Say you can't see "
                "where they are right now, and do not guess or make up a place.",
                person=ref.name,
            )
        age_seconds = max(0, (now - fix.ts) // 1000)
        # The household's own name for the spot, when the fix sits inside a saved
        # place's geofence: «喺屋企» is the answer a person wants, and carrying
        # place AND address together means the model never guesses between them.
        place_name: str | None = None
        movement: dict[str, Any] = {}
        try:
            places = await self._presence.places_for(
                circle_id=self._circle.circle_id, unit=self._unit,
            )
            for saved in places:
                if _within_place(fix.lat, fix.lng, saved):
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
                    f"This is the LAST RECORDED position, from {recorded_iso(fix.ts)}: "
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
            "recorded_iso": recorded_iso(fix.ts),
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
                _ok_note(place=place_name is not None, moving=bool(movement),
                         content_checks=self._content_checks),
            ))),
        }

    def _unavailable(self, note: str, **extra: Any) -> dict[str, Any]:
        return {"status": "unavailable", "note": note, **extra}
