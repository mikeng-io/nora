from __future__ import annotations

import logging
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from nora.agent.whereis import (
    Whereis,
    _dedupe,
    asked_about,
    count_refusal,
    names_places,
    note_whereabouts,
    presence_refusal,
)
from nora.location.app.circles import reader_for
from nora.location.app.circles import record_result as _record
from nora.location.domain.page_limits import habit_told
from nora.memory import note_beside

log = logging.getLogger("nora.tools")


def _make_location_read(deps):
    geocoder = deps.geocoder
    metrics = deps.metrics
    presence_source = deps.presence_source
    # A replayed pass never asks the collector for a fresh reading: it reads the record.
    refresher = None if deps.historical else deps.refresher
    room = deps.room

    async def location_read(person: str) -> dict:
        """Where somebody in this conversation is RIGHT NOW: a live reading, not a pattern.
        Call this when somebody asks where a person is.

        Give `person` as they were named. It forces a fresh reading first, so it
        may take a moment; only a member id goes out for that, never a coordinate.

        Returns `status`: ok, refused, not_found, ambiguous or unavailable, with
        a `note` on how to report it.

        Args:
            person: Who they asked about, exactly as they said it.
        """
        note_beside()  # Until somebody is found, it tells nothing of anybody.
        circles = await reader_for(deps).read()
        if presence_source is None or not circles:
            # Missing presence wiring cannot establish an empty result.
            _record(metrics, "location_read", "unavailable")
            return {
                "status": "unavailable",
                "note": "I can't check where people are right now. Say you have no "
                "way to see that, and do not guess.",
            }
        # First success wins. Otherwise prefer a non-refusal from an eligible circle to a refusal
        # from a circle that excludes the room.
        results: list[dict] = []
        unit = deps.read_unit()
        clearance = await deps.clearance()
        for circle in circles:
            out = await Whereis(
                room=room,
                circle=circle,
                presence=presence_source,
                zone=deps.zone,
                unit=unit,
                refresher=refresher,
                geocoder=geocoder,
                clearance=clearance,
                metrics=metrics,
                as_of=deps.historical,
            ).locate(
                person, now_ms=deps._now_ms(),
            )
            if str(out.get("status", "")) == "ok":
                _record(metrics, "location_read", "ok", age_seconds=out.get("age_seconds"))
                # Only place_read resolves street addresses, so it tracks live address disclosures.
                return out
            results.append(out)
        answer = next(
            (r for r in results if r.get("status") != "refused"),
            results[0],
        )
        _record(metrics, "location_read", str(answer.get("status", "unavailable")))
        return answer

    return location_read


def _make__been_clock(deps):
    def _been_clock(minute_of_day: float | None) -> str | None:
        if minute_of_day is None:
            return None
        m = round(minute_of_day) % 1440
        return f"{m // 60:02d}:{m % 60:02d}"

    return _been_clock


def _make__been_iso(deps):
    _been_tz_name = deps._been_tz_name

    def _been_iso(ts_ms: int) -> str:
        """Render RFC 3339 in the substrate's timezone."""
        return datetime.fromtimestamp(ts_ms / 1000, tz=ZoneInfo(_been_tz_name)).isoformat(
            timespec="seconds"
        )

    return _been_iso


async def telling_places(deps: Any) -> Any:
    """`deps` as these readers may hear of a place: under its saved name only where they may."""
    clearance = await deps.clearance()
    if clearance is not None and any(
            names_places(clearance, circle) for circle in await reader_for(deps).read()):
        return deps
    words = deps._place_words
    return SimpleNamespace(**{**vars(deps), "_place_words": lambda label, kind, saved: words(
        None if saved else label, kind, False)})


def _make__resolve_bound_place(deps):
    metrics = deps.metrics
    mobility = deps.mobility
    persons = deps.persons

    async def _resolve_bound_place(place_id: int) -> tuple[Any, str | None]:
        """Resolve a derived route place only for an eligible room."""
        circles = await reader_for(deps).read()
        if mobility is None or not circles:
            return None, None
        try:
            place = await mobility.place_by_id(place_id=place_id)
        except Exception:
            log.exception("route bound place read failed")
            return None, None
        if place is None:
            return None, None
        subject = (await room_access.canonical_person(place.subject_id)
                   if (room_access := getattr(deps.room, "access", None)) is not None
                   and not room_access.is_file_backend
                   else persons.subject_id_for(place.subject_id))
        reader = reader_for(deps)
        if reader.own_chat and not habit_told((await reader.viewer()).person_id, subject):
            return None, None
        for circle in circles:
            if not any(
                pid == subject for pid in circle.person_ids
            ):
                continue
            clearance = await deps.clearance()
            refusal = presence_refusal(clearance)
            if refusal is not None:
                count_refusal(metrics, "route_search", refusal)
            elif clearance.locates((subject,)):  # `circles` are the ones read just now
                from nora.infra.routes.places import Place

                name = (await telling_places(deps))._place_words(
                    place.label, place.kind, place.saved_place_id is not None)
                return Place(
                    place_id=f"derived:{place.id}",
                    name=name,
                    address=name,
                    lat=place.lat,
                    lng=place.lng,
                ), place.label
        return None, None

    return _resolve_bound_place


def _make__presence_audience(deps):
    metrics = deps.metrics
    room = deps.room
    _been_everyone = deps._been_everyone

    async def _presence_audience(
        circle: Any,
        asked: str | None,
        *,
        tool: str,
        anyone: str,
        people_phrase: str,
    ) -> tuple[tuple[Any, ...], dict | None]:
        """Resolve the audience for derived presence or explain the refusal."""
        view = await room.scope()
        clearance = await deps.clearance()
        refusal = presence_refusal(clearance)
        if clearance is None or refusal is not None:
            count_refusal(metrics, tool, refusal)
            return (), {
                "status": "unavailable",
                "note": "I can't confirm who is in this conversation right now, so I "
                f"can't say {anyone}. Say you couldn't check, without "
                "guessing or blaming anyone's sharing settings.",
            } if refusal == "unread" else {
                "status": "refused",
                "note": f"I can't share {people_phrase} in this conversation: location is off "
                "here, or nobody I know here shares it. Say so in one clause "
                "and do not hint at the pattern.",
            }
        # After the audience check, targets may come from the circle or room.
        if not asked or asked.casefold() in _been_everyone:
            refs = _dedupe(view.people)
            if not refs:
                return (), {
                    "status": "nothing_found",
                    "note": "I can't see who is in this conversation, so there "
                    "is no derived pattern to report. Say so, and do "
                    "not guess.",
                }
            refs = tuple(ref for ref in refs if clearance.locates((ref.person_id,)))
            if not refs or not await _eligible(deps, refs):
                return (), {"status": "unavailable",
                            "note": "I can't verify current location access."}
            note_whereabouts(*(ref.person_id for ref in refs))
            return refs, None
        matches = asked_about(asked, circle.people, view.people, clearance)
        if not matches:
            return (), {
                "status": "not_found",
                "note": "Nobody in this conversation goes by that. Say "
                "you're not sure who they mean, and do not guess.",
            }
        if len(matches) > 1:
            return (), {
                "status": "ambiguous",
                "could_be": [p.name for p in matches],
                "note": "More than one person here goes by that. Ask which one.",
            }
        if not clearance.locates((matches[0].person_id,)) or not await _eligible(deps, matches):
            return (), {"status": "unavailable",
                            "note": "I can't verify current location access."}
        note_whereabouts(matches[0].person_id)
        return (matches[0],), None

    return _presence_audience


async def _eligible(deps, refs) -> bool:
    reader = reader_for(deps)
    if not reader.managed:
        return True
    circles = await reader.read()
    eligible = {pid for circle in circles for pid in circle.person_ids}
    return all(ref.person_id in eligible for ref in refs)
