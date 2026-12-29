"""Unit rollups: co-locations, outings, daily daybooks, and weekly pair ties."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from nora.domain.presence import haversine_distance_m
from nora.domain.rollup_core import (
    LOCAL_TZ,
    LineageEntry,
    days_touched,
    iso_week,
    iso_week_bounds,
    local_date,
    local_day_bounds,
    message_lineage,
    overlap_ms,
    presence_lineage,
)


@dataclass(frozen=True)
class StaySpan:
    """A stay as the unit rollups read it: closed, or in progress (`open`), linked to its
    place in the same build.
    """

    person_id: str
    started_ts: int
    ended_ts: int
    lat: float
    lng: float
    radius_m: float
    open: bool = False
    place_kind: str | None = None
    place_label: str | None = None
    saved_place_id: str | None = None
    place_id: int | None = None


@dataclass(frozen=True)
class Home:
    """A member's home place in the current build (a place labelled `home`)."""

    person_id: str
    lat: float
    lng: float
    radius_m: float


@dataclass(frozen=True)
class Colocation:
    unit: str
    persons: tuple[str, ...]
    valid_from_ms: int
    valid_to_ms: int
    lat: float
    lng: float
    radius_m: float
    place_label: str | None
    saved_place_id: str | None
    at_home_of: tuple[str, ...]
    homes_unknown: tuple[str, ...]
    stay_count: int
    open: bool
    as_of_ms: int

    @property
    def lineage(self) -> tuple[LineageEntry, ...]:
        return presence_lineage(*self.persons)

    @property
    def is_outing(self) -> bool:
        """Two or more members proved away from every member's home (fail-closed if unknown)."""
        return (
            len(self.persons) >= 2 and not self.at_home_of and not self.homes_unknown
        )


@dataclass(frozen=True)
class Outing:
    unit: str
    persons: tuple[str, ...]
    valid_from_ms: int
    valid_to_ms: int
    lat: float
    lng: float
    place_label: str | None
    saved_place_id: str | None
    open: bool
    as_of_ms: int
    #: Omit geocoded areas at saved places.
    district: str | None = None
    city: str | None = None

    @property
    def lineage(self) -> tuple[LineageEntry, ...]:
        return presence_lineage(*self.persons)


def _haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    return haversine_distance_m(lat1, lng1, lat2, lng2)


def colocations(
    unit: str, stays: Sequence[StaySpan], *, homes: Mapping[str, Sequence[Home]],
    radius_m: float, min_overlap_ms: int, as_of_ms: int,
) -> list[Colocation]:
    """Sort stays before pairing distinct people to keep co-location results deterministic.
    Missing home data leaves home status unknown.
    """
    ordered = sorted(stays, key=lambda s: (s.started_ts, s.person_id, s.ended_ts, s.lat, s.lng))
    n = len(ordered)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    edges: list[tuple[int, int, int, int]] = []
    # Sweep by start: only stays that started before `a` ends can overlap it.
    for i, a in enumerate(ordered):
        for j in range(i + 1, n):
            b = ordered[j]
            if b.started_ts >= a.ended_ts:
                break
            if a.person_id == b.person_id:
                continue
            lo, hi = max(a.started_ts, b.started_ts), min(a.ended_ts, b.ended_ts)
            if hi - lo < min_overlap_ms:
                continue
            if _haversine_m(a.lat, a.lng, b.lat, b.lng) > radius_m:
                continue
            edges.append((i, j, lo, hi))
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[max(ri, rj)] = min(ri, rj)
    groups: dict[int, list[tuple[int, int, int, int]]] = {}
    for e in edges:
        groups.setdefault(find(e[0]), []).append(e)
    out: list[Colocation] = []
    for root in sorted(groups):
        group_edges = groups[root]
        members = sorted({i for e in group_edges for i in e[:2]})
        spans = [ordered[i] for i in members]
        start = min(e[2] for e in group_edges)
        end = max(e[3] for e in group_edges)
        weights = [max(1, e[3] - e[2]) for e in group_edges]
        total = sum(weights) * 2
        pairs = list(zip(group_edges, weights, strict=True))
        lat = sum((ordered[e[0]].lat + ordered[e[1]].lat) * w for e, w in pairs) / total
        lng = sum((ordered[e[0]].lng + ordered[e[1]].lng) * w for e, w in pairs) / total
        radius = max(_haversine_m(lat, lng, s.lat, s.lng) for s in spans)
        persons = tuple(sorted({s.person_id for s in spans}))
        at_home: list[str] = []
        unknown: list[str] = []
        for p in persons:
            places = homes.get(p, ())
            if not places:
                unknown.append(p)
                continue
            if any(
                _haversine_m(lat, lng, h.lat, h.lng) <= h.radius_m + radius_m
                for h in places
            ):
                at_home.append(p)
        saved = sorted({s.saved_place_id for s in spans if s.saved_place_id})
        labels = sorted({s.place_label for s in spans if s.place_label})
        out.append(Colocation(
            unit=unit, persons=persons, valid_from_ms=start, valid_to_ms=end,
            lat=lat, lng=lng, radius_m=radius,
            place_label=labels[0] if labels else None,
            saved_place_id=saved[0] if saved else None,
            at_home_of=tuple(at_home), homes_unknown=tuple(unknown),
            stay_count=len(spans),
            open=any(ordered[e[0]].open and ordered[e[1]].open for e in group_edges),
            # Row's own newest evidence, never the clock, so unchanged rows stay identical.
            as_of_ms=max(s.ended_ts for s in spans),
        ))
    return out


def outings(found: Sequence[Colocation]) -> list[Outing]:
    """The co-locations that are outings (`Colocation.is_outing`)."""
    return [
        Outing(
            unit=c.unit, persons=c.persons, valid_from_ms=c.valid_from_ms,
            valid_to_ms=c.valid_to_ms, lat=c.lat, lng=c.lng,
            place_label=c.place_label, saved_place_id=c.saved_place_id,
            open=c.open, as_of_ms=c.as_of_ms,
        )
        for c in found if c.is_outing
    ]


@dataclass(frozen=True)
class MessageFact:
    """One person-authored message in a unit room with resolved reply author and mentions."""

    id: int
    person_id: str
    room: str
    ts: int
    quoted_person: str | None = None
    mentioned: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReactionFact:
    """One reaction by a person to a message whose author is a person."""

    id: int
    person_id: str
    target_person: str
    room: str
    ts: int


@dataclass(frozen=True)
class SocialFact:
    """One social item a member posted (post, reel, or story frame) and its `taken_at`."""

    person_id: str
    ts: int


@dataclass(frozen=True)
class SocialInput:
    """Track each account's observation start because no recorded posts can mean no monitoring."""

    items: tuple[SocialFact, ...] = ()
    observed_from: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Daybook:
    unit: str
    person_id: str
    local_date: str
    stays: tuple[dict[str, Any], ...]
    stay_ms: int
    home_ms: int
    colocation_ms: int
    with_persons: tuple[str, ...]
    outings: int
    rooms: Mapping[str, int]
    messages: int
    reactions: int
    valid_from_ms: int
    valid_to_ms: int
    as_of_ms: int
    #: Social items taken that local day; None when unobserved, 0 when observed with none.
    items_posted: int | None = None

    @property
    def lineage(self) -> tuple[LineageEntry, ...]:
        entries = list(message_lineage(*self.rooms))
        if self.items_posted is not None:
            entries.append(LineageEntry("social", self.person_id, None))
        if self.stays or self.colocation_ms:
            entries.extend(presence_lineage(self.person_id, *self.with_persons))
        return tuple(entries)

    @property
    def silent(self) -> bool:
        """Nothing posted in any room and never at home: counted by silence deviation."""
        return self.messages == 0 and self.reactions == 0 and self.home_ms == 0


def daybooks(
    unit: str, members: Sequence[str], *, stays: Sequence[StaySpan],
    found: Sequence[Colocation], outings_found: Sequence[Outing],
    messages: Sequence[MessageFact], reactions: Sequence[ReactionFact],
    as_of_ms: int, tz_name: str = LOCAL_TZ, social: SocialInput | None = None,
) -> list[Daybook]:
    """Count outings without inferring attendance. Group posts by local publication date. None
    means no observation coverage and zero means observed with no posts.
    """
    member_set = set(members)
    social = social or SocialInput()
    per: dict[tuple[str, str], dict[str, Any]] = {}

    def slot(person: str, day: str) -> dict[str, Any]:
        return per.setdefault((person, day), {
            "stays": [], "stay_ms": 0, "home_ms": 0, "coloc_ms": 0,
            "with": set(), "outings": 0, "rooms": {}, "messages": 0, "reactions": 0,
            "items": 0, "newest": None,
        })

    def seen(row: dict[str, Any], ts: int) -> None:
        row["newest"] = ts if row["newest"] is None else max(row["newest"], ts)

    for s in stays:
        if s.person_id not in member_set:
            continue
        for day in days_touched(s.started_ts, s.ended_ts, tz_name):
            d0, d1 = local_day_bounds(day, tz_name)
            piece = overlap_ms(s.started_ts, s.ended_ts, d0, d1)
            if piece <= 0 and not (d0 <= s.started_ts < d1):
                continue
            row = slot(s.person_id, day)
            row["stays"].append({
                "from": max(s.started_ts, d0), "to": min(s.ended_ts, d1),
                "place_kind": s.place_kind, "place_label": s.place_label,
                "open": s.open,
            })
            row["stay_ms"] += piece
            seen(row, min(s.ended_ts, d1))
            if s.place_kind == "home":
                row["home_ms"] += piece
    for c in found:
        for p in c.persons:
            if p not in member_set:
                continue
            for day in days_touched(c.valid_from_ms, c.valid_to_ms, tz_name):
                d0, d1 = local_day_bounds(day, tz_name)
                piece = overlap_ms(c.valid_from_ms, c.valid_to_ms, d0, d1)
                if piece <= 0:
                    continue
                row = slot(p, day)
                row["coloc_ms"] += piece
                seen(row, min(c.as_of_ms, d1))
                row["with"].update(q for q in c.persons if q != p)
    for o in outings_found:
        for p in o.persons:
            if p in member_set:
                row = slot(p, local_date(o.valid_from_ms, tz_name))
                row["outings"] += 1
                seen(row, o.as_of_ms)
    for m in messages:
        if m.person_id not in member_set:
            continue
        row = slot(m.person_id, local_date(m.ts, tz_name))
        row["messages"] += 1
        row["rooms"][m.room] = row["rooms"].get(m.room, 0) + 1
        seen(row, m.ts)
    for r in reactions:
        if r.person_id not in member_set:
            continue
        row = slot(r.person_id, local_date(r.ts, tz_name))
        row["reactions"] += 1
        row["rooms"].setdefault(r.room, 0)
        seen(row, r.ts)
    for item in social.items:
        if item.person_id not in member_set:
            continue
        row = slot(item.person_id, local_date(item.ts, tz_name))
        row["items"] += 1
        seen(row, min(item.ts, as_of_ms))
    last_day = local_date(as_of_ms, tz_name)
    out: list[Daybook] = []
    for (person, day), row in sorted(per.items()):
        if day > last_day:
            continue
        d0, d1 = local_day_bounds(day, tz_name)
        since = social.observed_from.get(person)
        observed = since is not None and day >= local_date(since, tz_name)
        out.append(Daybook(
            unit=unit, person_id=person, local_date=day,
            stays=tuple(sorted(row["stays"], key=lambda x: (x["from"], x["to"]))),
            stay_ms=row["stay_ms"], home_ms=row["home_ms"],
            colocation_ms=row["coloc_ms"], with_persons=tuple(sorted(row["with"])),
            outings=row["outings"], rooms=dict(sorted(row["rooms"].items())),
            messages=row["messages"], reactions=row["reactions"],
            valid_from_ms=d0, valid_to_ms=d1,
            as_of_ms=row["newest"] if row["newest"] is not None else d0,
            items_posted=row["items"] if row["items"] or observed else None,
        ))
    return out


@dataclass(frozen=True)
class Tie:
    unit: str
    person_a: str
    person_b: str
    iso_week: str
    replies_ab: int
    replies_ba: int
    mentions_ab: int
    mentions_ba: int
    reactions_ab: int
    reactions_ba: int
    colocation_ms: int
    rooms: tuple[str, ...]
    valid_from_ms: int
    valid_to_ms: int
    as_of_ms: int

    @property
    def lineage(self) -> tuple[LineageEntry, ...]:
        entries = list(message_lineage(*self.rooms))
        if self.colocation_ms:
            entries.extend(presence_lineage(self.person_a, self.person_b))
        return tuple(entries)


def ties(
    unit: str, members: Sequence[str], *, messages: Sequence[MessageFact],
    reactions: Sequence[ReactionFact], found: Sequence[Colocation],
    as_of_ms: int, tz_name: str = LOCAL_TZ,
) -> list[Tie]:
    """One row per pair of members per ISO week in which they interacted, each direction apart."""
    member_set = set(members)
    acc: dict[tuple[str, str, str], dict[str, Any]] = {}

    def bump(src: str, dst: str, ts: int, what: str, room: str | None) -> None:
        if src == dst or src not in member_set or dst not in member_set:
            return
        a, b = sorted((src, dst))
        row = acc.setdefault((a, b, iso_week(ts, tz_name)), {
            "replies_ab": 0, "replies_ba": 0, "mentions_ab": 0, "mentions_ba": 0,
            "reactions_ab": 0, "reactions_ba": 0, "coloc": 0, "rooms": set(), "newest": ts,
        })
        row["newest"] = max(row["newest"], ts)
        row[f"{what}_{'ab' if src == a else 'ba'}"] += 1
        if room is not None:
            row["rooms"].add(room)

    for m in messages:
        if m.quoted_person is not None:
            bump(m.person_id, m.quoted_person, m.ts, "replies", m.room)
        for p in m.mentioned:
            bump(m.person_id, p, m.ts, "mentions", m.room)
    for r in reactions:
        bump(r.person_id, r.target_person, r.ts, "reactions", r.room)
    for c in found:
        people = [p for p in c.persons if p in member_set]
        for i, a in enumerate(people):
            for b in people[i + 1:]:
                cursor = c.valid_from_ms
                while cursor < c.valid_to_ms:
                    week = iso_week(cursor, tz_name)
                    w0, w1 = iso_week_bounds(week, tz_name)
                    piece = overlap_ms(c.valid_from_ms, c.valid_to_ms, w0, w1)
                    row = acc.setdefault((a, b, week), {
                        "replies_ab": 0, "replies_ba": 0, "mentions_ab": 0,
                        "mentions_ba": 0, "reactions_ab": 0, "reactions_ba": 0,
                        "coloc": 0, "rooms": set(), "newest": w0,
                    })
                    row["coloc"] += piece
                    row["newest"] = max(row["newest"], min(c.as_of_ms, w1))
                    cursor = w1
    out: list[Tie] = []
    for (a, b, week), row in sorted(acc.items()):
        w0, w1 = iso_week_bounds(week, tz_name)
        if w0 > as_of_ms:
            continue
        out.append(Tie(
            unit=unit, person_a=a, person_b=b, iso_week=week,
            replies_ab=row["replies_ab"], replies_ba=row["replies_ba"],
            mentions_ab=row["mentions_ab"], mentions_ba=row["mentions_ba"],
            reactions_ab=row["reactions_ab"], reactions_ba=row["reactions_ba"],
            colocation_ms=row["coloc"], rooms=tuple(sorted(row["rooms"])),
            valid_from_ms=w0, valid_to_ms=w1, as_of_ms=row["newest"],
        ))
    return out
