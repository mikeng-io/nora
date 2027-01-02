"""The position reads in a person's own web chat: what their map shows them, told in words."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from functools import wraps
from typing import Any
from zoneinfo import ZoneInfo

from nora.agent.room import _key, who_is_meant
from nora.agent.whereis import STALE_AFTER_MS, note_whereabouts, recorded_iso
from nora.domain.api import MAX_PAGE_LIMIT, ReadOutcome
from nora.domain.models import PersonRef
from nora.domain.presence_circles import CircleUnavailableError
from nora.location.app.circles import record_result as _record
from nora.location.domain.days import ShownStay, day_bounds
from nora.location.domain.page_limits import habit_told
from nora.location.domain.positions import PersonPosition, PlaceName
from nora.memory import note_beside, remember_own_note

Tool = Callable[..., Any]

#: How a person names themself; «mine» and the like never reach a name argument.
_ONESELF = frozenset({"", "me", "i", "myself", "self", "我", "自己", "我自己", "本人"})

_POINT = (
    "Never write lat/lng in a message or a record: pass them to place_read for a street address."
)


def in_own_chat(deps: Any, reader: Any, tools: dict[str, Tool]) -> dict[str, Tool]:
    """`tools` as they are, or in a person's own web chat what their map says in place of what
    reads positions in a room."""
    if not reader.own_chat:
        return tools
    own = _OwnChat(deps, reader)
    return {**tools, "location_read": own.where_now(tools["location_read"]),
            "location_query": own.where_then(tools["location_query"]),
            "routine_read": own.habits(tools["routine_read"])}


class _OwnChat:
    def __init__(self, deps: Any, reader: Any) -> None:
        self._deps, self._reader = deps, reader

    def _told(self, tool: str, answer: dict[str, Any], **detail: object) -> dict[str, Any]:
        _record(self._deps.metrics, tool, answer["status"], **detail)
        return answer

    async def _whom(self, asked: str | None) -> tuple[PersonRef | None, dict[str, Any] | None]:
        """Whom `asked` names of those the viewer may locate; anybody else reads as unknown."""
        note_beside()  # Until somebody is found, it tells nothing of anybody.
        circles = await self._reader.read()
        viewer = await self._reader.viewer()
        clearance = await self._deps.clearance()
        if clearance is None or clearance.location_unread:
            raise CircleUnavailableError("who may be located here is unavailable")
        people = {ref.person_id: ref for circle in circles for ref in circle.people
                  if clearance.locates((ref.person_id,))}
        name = _key(asked or "")
        if name in _ONESELF or name in self._deps._been_everyone:
            found = tuple(ref for ref in (people.get(viewer.person_id),) if ref is not None)
        else:
            found = who_is_meant(tuple(people.values()), name)
        if len(found) > 1:
            return None, {
                "status": "ambiguous", "could_be": [ref.name for ref in found],
                "note": "More than one person goes by that. Give «me» if they mean themselves, "
                        "else ask which one."}
        if not found:
            return None, {
                "status": "refused",
                "note": "The person you are talking with sees nobody of that name on their map. "
                        "Say that you can't tell them where that person is or has been. Do not "
                        "say why, and do not hint at what you know."}
        return found[0], None

    def _said_alone(self, asked: str | None, answer: dict[str, Any]) -> dict[str, Any]:
        """`answer`, and where everyone was asked about, that it is of the asker alone."""
        if _key(asked or "") not in self._deps._been_everyone:
            return answer
        return {**answer, "note": (
            "This is of the person asking alone, not of everyone: say so. Somebody else is asked "
            f"about by name. {answer.get('note', '')}").strip()}

    def where_now(self, tool: Tool) -> Tool:
        @wraps(tool)
        async def location_read(person: str) -> dict:
            ref, refused = await self._whom(person)
            if ref is None:
                return self._told("location_read", refused or {})
            if self._deps.refresher is not None:
                await self._deps.refresher.refresh(person_id=ref.person_id)
            read = await self._reader.map.positions.list_positions(
                (await self._reader.viewer()).person_id)
            if read.outcome is not ReadOutcome.OK or read.payload is None:
                return self._told("location_read", _unchecked(ref))
            shown = next((p for p in read.payload.items if p.person_id == ref.person_id), None)
            note_whereabouts(ref.person_id)
            answer = _unchecked(ref) if shown is None else _position(ref, shown, self._deps.zone)
            return self._told("location_read", self._said_alone(person, answer))

        return location_read

    def where_then(self, tool: Tool) -> Tool:
        @wraps(tool)
        async def location_query(
            what: str, name: str | None = None, days: int = 7, date: str | None = None,
        ) -> dict:
            if what != "day":
                return await self._only_theirs("location_query", name) or self._said_alone(
                    name, await tool(what=what, name=None, days=days, date=date))
            ref, refused = await self._whom(name)
            if ref is None:
                return self._told("location_query", refused or {})
            return self._told("location_query", self._said_alone(name, await self._day(ref, date)))

        return location_query

    def habits(self, tool: Tool) -> Tool:
        @wraps(tool)
        async def routine_read(*args: Any, name: str | None = None, **kwargs: Any) -> dict:
            # With no name the tool answers for the room's own person, whoever shares their name.
            return await self._only_theirs("routine_read", name) or self._said_alone(
                name, await tool(*args, name=None, **kwargs))

        return routine_read

    async def _only_theirs(self, tool: str, name: str | None) -> dict[str, Any] | None:
        ref, refused = await self._whom(name)
        if ref is not None and not habit_told(
                (await self._reader.viewer()).person_id, ref.person_id):
            refused = {
                "status": "refused",
                "note": "Here only their own habits are told, not another person's. Say so in one "
                        "clause. Where that person is now, or was on one day, can be asked for."}
        return None if refused is None else self._told(tool, refused)

    async def _day(self, ref: PersonRef, asked: str | None) -> dict[str, Any]:
        reads = self._reader.map
        zone = ZoneInfo(reads.timezone)
        clock = self._deps.clock
        today = (clock() if clock is not None else datetime.now(UTC)).astimezone(zone).date()
        try:
            day = date.fromisoformat(asked.strip()) if asked and asked.strip() else today
        except ValueError:
            return {"status": "unavailable",
                    "note": "I couldn't read that date. Give it as YYYY-MM-DD, or leave it out "
                            "for today."}
        since, until = day_bounds(day, reads.timezone)
        viewer = (await self._reader.viewer()).person_id
        window = {"since": since, "until": until, "person": ref.person_id, "cursor": None,
                  "limit": MAX_PAGE_LIMIT}
        stays, trips = await reads.days.stays(viewer, **window), await reads.days.trips(
            viewer, **window)
        if stays.payload is None or trips.payload is None:
            return _unchecked(ref)
        # Each read asks who shares for itself: a pause between the two takes back the first.
        seen = (await reads.days.shared_now(viewer)).get(ref.person_id)
        if any(one.person != seen for one in (*stays.payload.items, *trips.payload.items)):
            return _unchecked(ref)
        note_whereabouts(ref.person_id)

        def at(ms: int) -> str:
            return datetime.fromtimestamp(ms / 1000, tz=zone).isoformat(timespec="seconds")

        legs = [{**_stay(stay), "from": at(stay.from_ms), "to": at(stay.to_ms)}
                for stay in reversed(stays.payload.items)]
        ways = [{"left": _name(trip.from_place), "reached": _name(trip.to_place),
                 "from": at(trip.from_ms), "to": at(trip.to_ms)}
                for trip in reversed(trips.payload.items)]
        whole = stays.complete and trips.complete and not (
            stays.payload.next_cursor or trips.payload.next_cursor)
        head = {"person": ref.name, "date": day.isoformat()}
        if not legs and not ways:
            return {"status": "nothing_found" if whole else "unavailable", **head,
                    "note": "Nothing of that day is on their map. Say that you have nothing for "
                            "it, never that they stayed in or were nowhere."}
        note = ("Give the date with anything you say. Time between two entries was not seen: say "
                "nothing of it. A stay without a place has no name here. " + _POINT)
        if not whole:
            note += " A part of this day could not be read: say that it may not be all."
        return {"status": "ok" if whole else "partial", **head, "stays": legs, "trips": ways,
                "note": note}


def _unchecked(ref: PersonRef) -> dict[str, Any]:
    return {"status": "unavailable", "person": ref.name,
            "note": "I couldn't check that just now. Say that you couldn't check, and give no "
                    "place."}


def _name(place: PlaceName | None) -> str | None:
    """A place's name, kept from every other room and from any outside service."""
    if place is None:
        return None
    remember_own_note(place.name)
    return place.name


def _stay(stay: ShownStay) -> dict[str, Any]:
    named = _name(stay.place)
    return {"place": named} if named else {"lat": stay.row.lat, "lng": stay.row.lng}


def _position(ref: PersonRef, shown: PersonPosition, zone: ZoneInfo) -> dict[str, Any]:
    if shown.sharing == "not_sharing":
        return {"status": "ok", "person": ref.name, "sharing": False,
                "note": f"{ref.name} is not sharing their location now. Say that, and nothing of "
                        "where they were before."}
    at = shown.position
    if at is None:
        return _unchecked(ref)
    named = _name(shown.place)
    taken = int(at.taken_at.timestamp() * 1000)
    answer: dict[str, Any] = {
        "status": "ok", "person": ref.name, "age_seconds": at.age_seconds,
        "recorded_iso": recorded_iso(taken, zone),
        **({"place": named} if named else {"lat": at.latitude, "lng": at.longitude}),
        **({"driving": True} if at.driving else {}),
    }
    note = (f"{ref.name} is on the map of the person asking, so there is no doubt who is meant. "
            "Say how old this reading is (age_seconds).")
    if shown.staying is not None:
        since = "there_at_least_since" if shown.staying.longer else "there_since"
        answer[since] = recorded_iso(int(shown.staying.since.timestamp() * 1000), zone)
    if at.age_seconds * 1000 > STALE_AFTER_MS:
        answer["stale"] = True
        note += (" It is the last recorded position and not where they are now: say when it is "
                 "from.")
    return {**answer, "note": note if named else f"{note} {_POINT}"}
