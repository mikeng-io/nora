"""Normalize KMB and MTR arrivals. Keep KMB remarks because a null ETA can carry the only
explanation of a service restriction. Reject MTR's 108000-second placeholder and negative
countdowns because neither represents a future arrival. Read from KMB API spec v1.05 and MTR
Bus API v1.13 with Data Dictionary v1.19, checked against the live endpoints.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from nora.domain.blocks import wrap_outside_text

from .places import PlaceResolution

# Fixed offset, for the reason `nora.agent.tools` gives: Hong Kong has observed
# no DST since 1979, and a tz database lookup would differ between the container
# and a developer machine.
HKT = timezone(timedelta(hours=8), "HKT")

# Bound results because every subsequent model call repeats the tool response.
MAX_DIRECTIONS = 4
MAX_DEPARTURES = 3
# One operator sentence, long enough for the longest `rmk_en` seen in KMB's own
# specification ("This route only operates on Sundays and Public Holidays", 54
# characters) with room to spare.
MAX_NOTE_CHARS = 120
# `dest_en` runs to 33 characters ("HUNG SHUI KIU (HUNG FUK ESTATE)") and MTR's
# longest CSV name to 82. Truncated rather than refused: a clipped place name is
# still the right direction.
MAX_TOWARDS_CHARS = 60

# Anything further out than this is a sentinel or a fault, not a bus. MTR's
# `108000` origin marker is thirty hours; the longest real headway on either
# network is well under two.
MAX_HORIZON_SECONDS = 3 * 3600


@dataclass(frozen=True)
class Departure:
    at: str                 # RFC 3339, always with the +08:00 offset
    in_minutes: int
    scheduled: bool         # from a timetable, not from a bus anyone can see


@dataclass(frozen=True)
class Direction:
    towards: str
    departures: tuple[Departure, ...]


@dataclass(frozen=True)
class Answer:
    """One operator's reply, already normalised. `reachable` is not `bool(directions)`."""

    operator: str
    reachable: bool
    as_of: str | None = None
    directions: tuple[Direction, ...] = ()
    remark: str = ""
    truncated: bool = False


# ---- reading each wire format ------------------------------------------------

def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _seconds(value: Any) -> int | None:
    """A count of seconds that the operator sent as a string. None if it is not one."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _instant(value: Any) -> datetime | None:
    """Keep remarks when ETA parsing fails because they may explain missing service."""
    if not isinstance(value, str) or not value:
        return None
    try:
        # fromisoformat on Python 3.11+ reads the +08:00 offset and a trailing Z.
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=HKT)


def parse_mtr_clock(value: Any) -> datetime | None:
    """Accept slash and dash dates because MTR's live format differs from its data dictionary."""
    text = _text(value).replace("/", "-")
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=HKT)
    except ValueError:
        return None


def _eta_seq(row: Mapping[str, Any]) -> int:
    """Use 99 to sort missing sequence numbers after the three scheduled arrivals."""
    value = row.get("eta_seq")
    return value if isinstance(value, int) else 99


def _departure(at: datetime, now: datetime, *, scheduled: bool) -> Departure | None:
    delta = (at - now).total_seconds()
    if delta < -30 or delta > MAX_HORIZON_SECONDS:
        # A bus thirty seconds in the past is «now»; one that left two minutes
        # ago is gone, and offering it is the tool being confidently wrong.
        return None
    return Departure(
        at=at.isoformat(timespec="seconds"),
        in_minutes=max(0, round(delta / 60)),
        scheduled=scheduled,
    )


def read_kmb(payload: Any) -> Answer:
    """Select the first stop per direction because downstream arrival times cannot establish
    origin departures.
    """
    if not isinstance(payload, dict):
        return Answer(operator="KMB", reachable=False)
    rows = [row for row in payload.get("data") or [] if isinstance(row, dict)]
    now = _instant(payload.get("generated_timestamp"))
    if now is None:
        now = _instant(next((r.get("data_timestamp") for r in rows), None))
    if now is None:
        return Answer(operator="KMB", reachable=True)

    by_direction: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_direction.setdefault(_text(row.get("dir")) or "?", []).append(row)

    directions: list[Direction] = []
    remarks: list[str] = []
    truncated = len(by_direction) > MAX_DIRECTIONS
    for rows_for_direction in list(by_direction.values())[:MAX_DIRECTIONS]:
        seqs = [r["seq"] for r in rows_for_direction if isinstance(r.get("seq"), int)]
        first_seq = min(seqs) if seqs else None
        at_origin = [r for r in rows_for_direction if r.get("seq") == first_seq]
        at_origin.sort(key=_eta_seq)
        departures: list[Departure] = []
        for row in at_origin:
            instant = _instant(row.get("eta"))
            if instant is None:
                # `eta: null` — the row exists only to carry its reason.
                remarks.append(_text(row.get("rmk_en")))
                continue
            # KMB says in words what MTR says in a flag. "Scheduled Bus" is the
            # timetable; an empty remark is a bus the system is tracking.
            departure = _departure(
                instant, now, scheduled=_text(row.get("rmk_en")).lower() == "scheduled bus",
            )
            if departure is not None:
                departures.append(departure)
        truncated = truncated or len(departures) > MAX_DEPARTURES
        if departures:
            directions.append(Direction(
                towards=_text(at_origin[0].get("dest_en"))[:MAX_TOWARDS_CHARS] or "?",
                departures=tuple(departures[:MAX_DEPARTURES]),
            ))
    return Answer(
        operator="KMB", reachable=True,
        as_of=now.isoformat(timespec="seconds"),
        directions=tuple(directions),
        remark=_pick_remark(remarks),
        truncated=truncated,
    )


def _stop_seconds(bus: Mapping[str, Any]) -> int | None:
    """Prefer arrival because terminals report zero departure. At origins ignore 108000."""
    arrival = _seconds(bus.get("arrivalTimeInSecond"))
    if arrival is not None and arrival <= MAX_HORIZON_SECONDS:
        return arrival
    return _seconds(bus.get("departureTimeInSecond"))


def read_mtr(
    payload: Any,
    towards: Mapping[str, str],
    at_stops: frozenset[str] | None = None,
) -> Answer:
    """Resolve destinations from the catalogue because MTR supplies only line references. None
    for stops selects origin departures.
    """
    if not isinstance(payload, dict):
        return Answer(operator="MTR", reachable=False)
    stops = [stop for stop in payload.get("busStop") or [] if isinstance(stop, dict)]
    now = parse_mtr_clock(payload.get("routeStatusTime"))
    if now is None:
        return Answer(operator="MTR", reachable=True)

    origins: dict[str, dict[str, Any]] = {}
    for stop in stops:
        if at_stops is not None and _text(stop.get("busStopId")) not in at_stops:
            continue
        for bus in stop.get("bus") or []:
            if not isinstance(bus, dict):
                continue
            origins.setdefault(_text(bus.get("lineRef")), stop)

    directions: list[Direction] = []
    truncated = len(origins) > MAX_DIRECTIONS
    for line_ref, stop in list(origins.items())[:MAX_DIRECTIONS]:
        if _text(stop.get("isSuspended")) == "1":
            continue
        departures: list[Departure] = []
        for bus in stop.get("bus") or []:
            if not isinstance(bus, dict) or _text(bus.get("lineRef")) != line_ref:
                continue
            seconds = (
                _stop_seconds(bus) if at_stops is not None
                else _seconds(bus.get("departureTimeInSecond"))
            )
            if seconds is None:
                continue
            # isScheduled "1" is a timetable entry, "0" a bus the system sees: different claims.
            departure = _departure(
                now + timedelta(seconds=seconds), now,
                scheduled=_text(bus.get("isScheduled")) != "0",
            )
            if departure is not None:
                departures.append(departure)
        departures.sort(key=lambda d: d.in_minutes)
        truncated = truncated or len(departures) > MAX_DEPARTURES
        if departures:
            directions.append(Direction(
                towards=(towards.get(line_ref) or line_ref)[:MAX_TOWARDS_CHARS],
                departures=tuple(departures[:MAX_DEPARTURES]),
            ))
    return Answer(
        operator="MTR", reachable=True,
        as_of=now.isoformat(timespec="seconds"),
        directions=tuple(directions),
        truncated=truncated,
    )


def _pick_remark(remarks: Iterable[str]) -> str:
    """Prefer the longest remark because KMB's service restrictions are longer than boilerplate."""
    candidates = sorted({r for r in remarks if r}, key=len, reverse=True)
    return candidates[0][:MAX_NOTE_CHARS] if candidates else ""


# ---- the one public entry point ---------------------------------------------

# Distinguish an unknown route from a service with no arrivals. Saying no buses are running
# would imply the route exists.
_NOTE_OK_LIVE = "These are live times for right now, not for a later bus."
_NOTE_OK_FROM_START = (
    " They leave from the START of each direction, so a bus reaches a stop "
    "further along later than that."
)
_NOTE_OK_NO_STOP = (
    " I do not know which stop anyone is at, so do not name one. If they NAMED a "
    "place, call again with it as `near` for times at that stop."
)
_NOTE_AT_STOP = (
    "These are the next buses AT the stop in `near`, one entry per direction that "
    "calls there, live for right now."
)
_NOTE_SCHEDULED = (
    " A departure with `scheduled` true came off the timetable, not off a bus "
    "anybody can see: say so if you quote it."
)
_NOTE_STOP_NO_SERVICE = (
    "That route is real and does stop at the place in `near`, but nothing is "
    "showing there right now; the last buses have most likely gone. Say that, "
    "and do not say the route skips that stop or invent a time."
)
# Distinguish unknown places from known stops the route skips.
_NEAR_SUFFIX = {
    "not_on_route": (
        " About the place they named: it is a real stop, but this route does "
        "not go there. Say exactly that; do not say the place does not exist."
    ),
    "not_found": (
        " About the place they named: no bus stop in either operator's data "
        "goes by that name. Say you do not know that stop and ask them to "
        "check the name, without guessing one."
    ),
    "ambiguous": (
        " About the place they named: it matches stops in more than one "
        "place, listed in `near.could_be`. Ask which one they mean."
    ),
    "unavailable": (
        " About the place they named: I could not read the stop data just "
        "now, so I cannot say whether this route goes there. Say so if it "
        "matters."
    ),
}
_NOTE_NO_SUCH_ROUTE = (
    "Neither KMB nor MTR lists a route with that number. Say you cannot find that "
    "route and ask them to check it. Do NOT say there are no buses: that is a "
    "different claim, and false about a route that does not exist."
)
_NOTE_NO_SERVICE = (
    "That route is real, and nothing is showing on it right now; the last buses "
    "have most likely gone for the night. Say that, and do not say the route "
    "does not exist or invent a time."
)
_NOTE_UNAVAILABLE = (
    "I could not reach the bus data just now, so I know nothing about this route "
    "either way. Say you cannot check, never that there are no buses or that "
    "the route does not exist."
)


def _ok_note(near: PlaceResolution | None, directions: Sequence[dict[str, Any]]) -> str:
    """Mention timetable estimates and origin times only when the reported fields support them."""
    if near is not None and near.status == "ok":
        note = _NOTE_AT_STOP
    elif near is None:
        note = _NOTE_OK_LIVE + _NOTE_OK_FROM_START + _NOTE_OK_NO_STOP
    else:
        note = _with_near(_NOTE_OK_LIVE + _NOTE_OK_FROM_START, near)
    if any(dep.get("scheduled") for d in directions for dep in d.get("departures", ())):
        note += _NOTE_SCHEDULED
    return note


def describe(
    route: str,
    facts_complete: bool,
    known_operators: Sequence[str],
    answers: Sequence[Answer],
    near: PlaceResolution | None = None,
) -> dict[str, Any]:
    """Return bounded arrival facts and separate place status. Wrap operator remarks because
    typed envelopes still carry outside prose.
    """
    # Drop empty route keys because echoing rejected input would turn arbitrary text into a
    # route label.
    echo: dict[str, Any] = {"route": route} if route else {}
    if not known_operators:
        if not facts_complete:
            return {"status": "unavailable", **echo, "known_route": None,
                    "note": _NOTE_UNAVAILABLE}
        return {"status": "nothing_found", **echo, "known_route": False,
                "note": _NOTE_NO_SUCH_ROUTE}

    at_stop = near is not None and near.status == "ok"
    answered = [a for a in answers if a.reachable]
    if not answered:
        return {"status": "unavailable", **echo, "known_route": True,
                **_near_fields(near), "note": _with_near(_NOTE_UNAVAILABLE, near)}

    with_service = [a for a in answered if a.directions]
    remark = _pick_remark(a.remark for a in answered)
    if not with_service:
        out: dict[str, Any] = {
            "status": "nothing_found", **echo, "known_route": True,
            "operator": "/".join(a.operator for a in answered),
            **_near_fields(near),
            "note": (_NOTE_STOP_NO_SERVICE if at_stop
                     else _with_near(_NOTE_NO_SERVICE, near)),
        }
        if remark:
            out["operator_note"] = wrap_outside_text(
                "transit_remark", answered[0].operator, remark,
            )
        return out

    stamps = sorted(a.as_of for a in with_service if a.as_of)
    directions: list[dict[str, Any]] = []
    for answer in with_service:
        for direction in answer.directions:
            rendered: dict[str, Any] = {
                "towards": direction.towards,
                "departures": [
                    {"at": d.at, "in_minutes": d.in_minutes, "scheduled": d.scheduled}
                    for d in direction.departures
                ],
            }
            # Label operators per direction only when a route is ambiguous.
            if len(with_service) > 1:
                rendered["operator"] = answer.operator
            directions.append(rendered)

    note = _ok_note(near, directions[:MAX_DIRECTIONS])
    result: dict[str, Any] = {
        "status": "ok", **echo, "known_route": True,
        "operator": "/".join(a.operator for a in with_service),
        "as_of": stamps[0] if stamps else None,
        **_near_fields(near),
        "directions": directions[:MAX_DIRECTIONS],
        "truncated": any(a.truncated for a in with_service) or len(directions) > MAX_DIRECTIONS,
        "note": note,
    }
    if remark:
        result["operator_note"] = wrap_outside_text(
            "transit_remark", with_service[0].operator, remark,
        )
    return result


def _near_fields(near: PlaceResolution | None) -> dict[str, Any]:
    """Expose stop names and candidates without disclosing internal stop ids."""
    if near is None:
        return {}
    rendered: dict[str, Any] = {"status": near.status, "asked": near.asked}
    if near.place:
        rendered["stop"] = near.place
    if near.could_be:
        rendered["could_be"] = list(near.could_be)
    return {"near": rendered}


def _with_near(note: str, near: PlaceResolution | None) -> str:
    """Add a place explanation only for unresolved stops."""
    if near is None or near.status == "ok":
        return note
    return note + _NEAR_SUFFIX.get(near.status, "")


