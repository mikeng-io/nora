from __future__ import annotations

import logging
from datetime import UTC, datetime
from functools import partial
from types import SimpleNamespace
from typing import Literal
from zoneinfo import ZoneInfo

from nora.agent.whereis import (
    STALE_AFTER_MS,
    note_whereabouts,
)
from nora.domain.mobility_habits import trip_patterns
from nora.domain.mobility_place_forecast import detect_stay_anomalies
from nora.location.adapters.tools.presence import (
    _make__been_clock,
    _make__been_iso,
    _make__presence_audience,
    telling_places,
)
from nora.location.app.circles import reader_for
from nora.location.app.circles import record_result as _record
from nora.memory import note_beside

log = logging.getLogger("nora.tools")


def _make_location_query(deps):
    async def location_query(
        what: Literal["day", "places", "rhythm", "routes"],
        name: str | None = None,
        days: int = 7,
        date: str | None = None,
    ) -> dict:
        """Where somebody in this conversation HAS BEEN: today, usually, repeatedly.
        Call this for HISTORY questions about movement.

        Never for where someone is RIGHT NOW; that is `location_read`. A personal
        place name resolves through `place_list`.

        `what` is `day` (one day's trips and stops), `places` (their usual
        places, each `home`, `work` or `unlabeled`), `rhythm` (the hours of the
        week they usually stop somewhere) or `routes` (repeated trips and their
        corridors). Went to work today? Read `day` with `places`.

        Returns `status`: ok, partial, nothing_found, unavailable, refused,
        not_found or ambiguous, with a `note` on how to report it.

        Args:
            what: Which arm: "day", "places", "rhythm" or "routes".
            name: Who they asked about, exactly as they said it. Leave it out
                for the people in THIS conversation (or pass "everyone"): the
                group asking about the group.
            days: How far back, in days (default 7, capped at 90). Used by
                "rhythm" and "routes"; "places" carries its own first/last
                seen.
            date: For "day" only: the day they mean, "YYYY-MM-DD". Leave out
                for today.
        """
        from nora.location.adapters.tools.routes import _make__bind_place

        note_beside()  # Until somebody is found, it tells nothing of anybody.
        here = await telling_places(deps)
        c = SimpleNamespace(
            what=what,
            name=name,
            days=days,
            date=date,
            clock=deps.clock,
            metrics=deps.metrics,
            mobility=deps.mobility,
            persons=deps.persons,
            presence_circles=await reader_for(deps).read(),
            presence_source=deps.presence_source,
            _been_anomaly_min_samples=deps._been_anomaly_min_samples,
            _been_anomaly_z=deps._been_anomaly_z,
            _been_arms=deps._been_arms,
            _been_clock=_make__been_clock(deps),
            _been_day_ms=deps._been_day_ms,
            _been_iso=_make__been_iso(deps),
            _been_max_days=deps._been_max_days,
            _been_novelty_radius_m=deps._been_novelty_radius_m,
            _been_tz_name=deps._been_tz_name,
            _bind_place=_make__bind_place(deps),
            _place_words=here._place_words,
            _presence_audience=_make__presence_audience(deps),
        )
        k_, _, v_ = await _location_query__check_what(c)
        if k_:
            return v_
        k_, _, v_ = await _location_query__usual_trips(c)
        if k_:
            return v_
        c._been_read = partial(_location_query__been_read, c)
        k_, _, v_ = await _location_query__ok_note(c)
        if k_:
            return v_
        k_, _, v_ = await _location_query__been_through(c)
        if k_:
            return v_
        k_, _, v_ = await _location_query__answer(c)
        if k_:
            return v_
        return None  # type: ignore[return-value]

    return location_query


async def _location_query__check_what(c):
    if str(c.what) not in c._been_arms:
        _record(c.metrics, "location_query", "unavailable", reason="what")
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": (
                    "I can't answer that with "
                    "location_query. It answers a day, usual places, a usual weekly rhythm, or "
                    "repeated routes."
                ),
            },
        )
    if c.mobility is None or not c.presence_circles:
        _record(c.metrics, "location_query", "unavailable")
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": (
                    "I can't check where people have "
                    "been right now. Say you have no way to see that, and do not guess."
                ),
            },
        )
    try:
        c.now_ms = int((c.clock() if c.clock is not None else datetime.now(UTC)).timestamp() * 1000)
        c.window_days = min(max(int(c.days), 0), c._been_max_days)
    except (TypeError, ValueError):
        _record(c.metrics, "location_query", "unavailable", reason="window")
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": ("I couldn't read the window you gave me. Say so, and do not guess one."),
            },
        )
    c.window_ms = c.window_days * c._been_day_ms
    c.day_start_ms = c.day_end_ms = c.day_iso = None
    if c.what == "day":
        c.hk = ZoneInfo(c._been_tz_name)
        try:
            c.day = (
                datetime.strptime(str(c.date).strip(), "%Y-%m-%d").date()
                if c.date and str(c.date).strip()
                else datetime.fromtimestamp(c.now_ms / 1000, tz=c.hk).date()
            )
        except ValueError:
            _record(c.metrics, "location_query", "unavailable", reason="date")
            return (
                True,
                None,
                {
                    "status": "unavailable",
                    "note": (
                        "I couldn't read that date. "
                        "Give it as YYYY-MM-DD, or leave it out for today."
                    ),
                },
            )
        c.day_start_ms = int(
            datetime(c.day.year, c.day.month, c.day.day, tzinfo=c.hk).timestamp() * 1000
        )
        c.day_end_ms = c.day_start_ms + c._been_day_ms
        c.day_iso = c.day.isoformat()

    async def _been_last_recorded(circle, ref) -> int | None:
        """Return the newest raw fix timestamp for this subject."""
        if c.presence_source is None:
            return None
        fix = await c.presence_source.latest_fix(
            circle_id=circle.circle_id, person_id=ref.person_id
        )
        return fix.ts if fix is not None else None

    c._been_last_recorded = _been_last_recorded
    return (False, None, None)


async def _location_query__usual_trips(c):

    async def _been_usual_trips(subject_id: str, owner: str) -> list[dict]:
        """Read journeys the person repeats between places."""
        try:
            stays = await c.mobility.stays_for_subject(subject_id=subject_id)
            trips = await c.mobility.trips_for_subject(subject_id=subject_id)
            places = {p.id: p for p in await c.mobility.places_for_subject(subject_id=subject_id)}
        except Exception:
            log.exception("location_query usual trips failed; routes answered without them")
            return []

        def _name(pid: int) -> str:
            p = places.get(pid)
            if p is None:
                return "a place they go"
            return c._bind_place(
                c._place_words(p.label, p.kind, p.saved_place_id is not None), p.id, owner
            )

        out = []
        for pattern in trip_patterns(stays, trips, tz_name=c._been_tz_name)[:8]:
            takes = (
                f"about {pattern.median_minutes} min"
                if pattern.usual_max_minutes - pattern.usual_min_minutes < 5
                else (f"{pattern.usual_min_minutes}-{pattern.usual_max_minutes} min")
            )
            out.append(
                {
                    "from": _name(pattern.origin_id),
                    "to": _name(pattern.destination_id),
                    ("when"): f"{pattern.day_type} {pattern.time_of_day}s",
                    "usually_takes": takes,
                }
            )
        return out

    c._been_usual_trips = _been_usual_trips

    async def _been_mark_unusual(subject_id: str, day_stays: list[dict]) -> None:
        """Mark how each stay differed from the usual pattern."""
        if not day_stays:
            return
        try:
            history = await c.mobility.stays_for_subject(subject_id=subject_id)
            labels = {
                p.id: c._place_words(p.label, p.kind, p.saved_place_id is not None)
                for p in await c.mobility.places_for_subject(subject_id=subject_id)
            }
            by_start = {h.started_ts: h for h in history}
            computed: list[tuple[dict, list[dict]]] = []
            for row in day_stays:
                stay = by_start.get(row["started_ts"])
                if stay is None:
                    continue
                flags = []
                for a in detect_stay_anomalies(
                    stay,
                    history=history,
                    tz_name=c._been_tz_name,
                    min_samples=c._been_anomaly_min_samples,
                    z_threshold=c._been_anomaly_z,
                    novelty_radius_m=c._been_novelty_radius_m,
                ):
                    flag: dict = {"kind": a.kind}
                    if a.kind == "duration":
                        flag |= {
                            "minutes": round((a.observed or 0) / 60000),
                            "usual_minutes": round((a.expected or 0) / 60000),
                        }
                    elif a.kind in ("arrival", "departure"):
                        flag |= {
                            "at": c._been_clock(a.observed),
                            "usually": c._been_clock(a.expected),
                        }
                    elif a.kind == "unusual_place":
                        flag["usually_at"] = labels.get(a.expected_place_id)
                    flags.append(flag)
                if flags:
                    computed.append((row, flags))
        except Exception:
            log.exception("location_query unusual-stay flags failed; day answered without them")
            return
        for row, flags in computed:
            row["unusual"] = flags

    c._been_mark_unusual = _been_mark_unusual
    return (False, None, None)


async def _location_query__ok_note(c):

    def _been_ok_note(people: list[dict]) -> str:
        """Supply reporting guidance for the selected arm and window."""
        if c.what == "day":
            note = (
                f"Give the date ({c.day_iso}) with anything you quote. "
                "Never write lat/lng in a message or a record."
            )
            if any(s.get("unusual") for p in people for s in p.get("stays", ())):
                note += (
                    " A stay with unusual differed from their own usual at that place, as "
                    "listed: say it as a comparison with their past, never as a judgement of them."
                )
            if any(s.get("place_kind") is None for p in people for s in p.get("stays", ())):
                note += (
                    " A stay with no place_kind was not matched to a place: say that plainly, "
                    "and never guess a neighbourhood from its lat/lng (place_read can name "
                    "the spot)."
                )
            return note
        if c.what == "places":
            note = (
                "These are usual places and say nothing about where anyone is now. Quote a "
                "stay count or dwell time with its span (first_seen_iso to last_seen_iso)."
            )
            if any(pl.get("kind") == "unlabeled" for p in people for pl in p.get("places", ())):
                note += (
                    " A place of kind unlabeled has no home or work pattern: never call it "
                    "their home or their work. Call a place by its `name`. A name that says "
                    "«near» a street is a place they stop at by that street, for as long as "
                    "its dwell says: not the street, and not a road they passed. Do not "
                    "invent a name."
                )
            return note
        return (
            f"This is a pattern over the past {c.window_days} days and says nothing about "
            f"where anyone is now. Quote every count with that window."
        )

    c._been_ok_note = _been_ok_note
    return (False, None, None)


async def _location_query__been_through(c):

    async def _been_through(circle) -> dict:
        """Check the presence audience before reading a circle."""
        asked = None if c.name is None else str(c.name).strip()
        refs, refusal = await c._presence_audience(
            circle,
            asked,
            tool="location_query",
            anyone=("where anyone has been"),
            people_phrase="where people have been",
        )
        if refusal is not None:
            return refusal
        note_whereabouts(*(ref.person_id for ref in refs))
        window_end_ms = c.now_ms if c.day_end_ms is None else min(c.now_ms, c.day_end_ms)
        try:
            people: list[dict] = []
            stopped: list[dict] = []
            unavailable: list[dict] = []
            held_windows = getattr(c.mobility, "unavailable_windows", None)
            start = c.day_start_ms if c.what == "day" else c.now_ms - c.window_ms
            if c.what == "places":
                start = 0
            seen_subjects: set[str] = set()
            for ref in refs:
                subject_id = c.persons.subject_id_for(ref.person_id)
                if subject_id in seen_subjects:
                    continue
                seen_subjects.add(subject_id)
                payload = await c._been_read(subject_id, ref.name)
                if (not payload and held_windows is not None
                        and start is not None and start < window_end_ms
                        and await held_windows(subject_id, c.what, start, window_end_ms)):
                    unavailable.append({
                        "person": ref.name, "from": c._been_iso(start),
                        "to": c._been_iso(window_end_ms),
                    })
                    continue
                last_ms = await c._been_last_recorded(circle, ref)
                edge: dict = {}
                if last_ms is not None:
                    edge["last_recorded_iso"] = c._been_iso(last_ms)
                    if window_end_ms - last_ms > STALE_AFTER_MS:
                        stopped.append({"person": ref.name, **edge})
                if payload:
                    people.append({"person": ref.name, **payload, **edge})
        except Exception:
            log.exception("location_query read failed")
            return {
                "status": "unavailable",
                "note": (
                    "I couldn't check where they've been just "
                    "now. Say you couldn't look, not that there is no pattern."
                ),
            }
        coverage: dict = {}
        if stopped:
            coverage = {
                "recording_stopped": stopped,
                "recording_note": (
                    "Location tracking "
                    "recorded nothing for these people after their last_recorded_iso. Their "
                    "history "
                    "ends there: what came after is missing, not them staying put. Say where the "
                    "record stops; do not fill it in."
                ),
            }
        if unavailable:
            coverage["unavailable_windows"] = unavailable
            if not people:
                return {"status": "unavailable", **coverage}
        if not people:
            target = asked if asked else "anyone here"
            if c.what == "day":
                target = f"{target} on {c.day_iso}"
            return {
                "status": "nothing_found",
                "note": (
                    f"I have no derived pattern for {target} "
                    f"yet; nothing is recorded in this window. Say there's nothing yet, and do not "
                    f"invent one."
                ),
                **coverage,
            }
        return {
            "status": "partial" if unavailable else "ok",
            "what": c.what,
            "window": {"date": c.day_iso} if c.what == "day" else {("days"): c.window_days},
            "people": people,
            **coverage,
            "note": c._been_ok_note(people),
        }

    c._been_through = _been_through
    c.results: list[dict] = []
    for _w1 in c.presence_circles:
        c.circle = _w1
        c.out = await c._been_through(c.circle)
        if c.out.get("status") in {"ok", "partial"}:
            _record(c.metrics, "location_query", c.out["status"], what=c.what,
                    people=len(c.out["people"]))
            return (True, None, c.out)
        c.results.append(c.out)
    c.answer = next((r for r in c.results if r.get("status") != "refused"), c.results[0])
    _record(c.metrics, "location_query", str(c.answer.get("status", "unavailable")))
    return (False, None, None)


async def _location_query__answer(c):
    return (True, None, c.answer)


async def _location_query__been_read__places(c):
    if c.what == "places":
        c.rows = await c.mobility.places_with_aggregates(subject_id=c.subject_id)
        c.places = [
            {
                k: row[k]
                for k in (
                    "kind",
                    "saved",
                    "confidence",
                    "first_seen_ts",
                    ("last_seen_ts"),
                    "stay_count",
                    "total_dwell_ms",
                )
            }
            | {
                "first_seen_iso": c._been_iso(row["first_seen_ts"]),
                "last_seen_iso": c._been_iso(row["last_seen_ts"]),
                "name": c._bind_place(
                    c._place_words(row["label"], row["kind"], bool(row["saved"])),
                    row["id"],
                    c.owner,
                ),
            }
            for row in c.rows
        ]
        return (True, None, {"places": c.places} if c.places else {})
    if c.what == "rhythm":
        c.bins = await c.mobility.rhythm_bins(subject_id=c.subject_id, window_ms=c.window_ms)
        return (True, None, {"rhythm": c.bins} if c.bins else {})
    if c.what == "routes":
        c.out = await c.mobility.trips_with_corridors(
            subject_id=c.subject_id, window_ms=c.window_ms
        )
        c.corridors = [
            {k: __cv[k] for k in ("id", "sample_count", "first_seen_ts", "last_seen_ts")}
            | {
                ("first_seen_iso"): c._been_iso(__cv["first_seen_ts"]),
                "last_seen_iso": c._been_iso(__cv["last_seen_ts"]),
            }
            for __cv in c.out["corridors"]
        ]
        if not c.out["trips"] and (not c.corridors):
            return (True, None, {})
        c.trips = [
            {
                k: t[k]
                for k in (
                    "id",
                    "started_ts",
                    "ended_ts",
                    "distance_m",
                    "avg_speed_kmh",
                    ("fix_count"),
                    "corridor_id",
                )
            }
            | {"started_iso": c._been_iso(t["started_ts"]), "ended_iso": c._been_iso(t["ended_ts"])}
            for t in c.out["trips"]
        ]
        c.usual = await c._been_usual_trips(c.subject_id, c.owner)
        return (
            True,
            None,
            {
                "trips": c.trips,
                "corridors": c.corridors,
                **({"usual_trips": c.usual} if c.usual else {}),
            },
        )
    if c.day_start_ms is None:
        raise RuntimeError(
            "location_query: what='day' without a day window — day_start_ms is bound "
            "by the same branch that reaches here"
        )
    c.fetch_ms = c.now_ms - c.day_start_ms
    if not 0 <= c.fetch_ms <= c._been_max_days * c._been_day_ms:
        return (True, None, {})
    c.stays = await c.mobility.stays_for_subject_window(
        subject_id=c.subject_id, window_ms=c.fetch_ms
    )
    return (False, None, None)


async def _location_query__been_read__stays(c):
    c.day_stays = [
        {
            **{k: v for k, v in s.items() if k not in ("place_label", "place_saved")},
            ("place"): c._place_words(
                s.get("place_label"), s["place_kind"], bool(s.get("place_saved"))
            )
            if s.get("place_kind")
            else None,
            "started_iso": c._been_iso(s["started_ts"]),
            "ended_iso": c._been_iso(s["ended_ts"]),
        }
        for s in c.stays
        if s["started_ts"] < c.day_end_ms
    ]
    await c._been_mark_unusual(c.subject_id, c.day_stays)
    c.out = await c.mobility.trips_with_corridors(subject_id=c.subject_id, window_ms=c.fetch_ms)
    c.day_trips = [
        {k: t[k] for k in ("started_ts", "ended_ts", "distance_m", "avg_speed_kmh", ("fix_count"))}
        | {"started_iso": c._been_iso(t["started_ts"]), "ended_iso": c._been_iso(t["ended_ts"])}
        for t in c.out["trips"]
        if t["started_ts"] < c.day_end_ms
    ]
    if not c.day_stays and (not c.day_trips):
        return (True, None, {})
    return (True, None, {"stays": c.day_stays, "trips": c.day_trips})


async def _location_query__been_read(c, subject_id, owner):
    """Read one arm for one subject without selecting coordinates."""
    c.subject_id = subject_id
    c.owner = owner
    k_, _, v_ = await _location_query__been_read__places(c)
    if k_:
        return v_
    k_, _, v_ = await _location_query__been_read__stays(c)
    if k_:
        return v_
