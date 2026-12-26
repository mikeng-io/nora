"""Which workplace is none, because the person only passes through it on a working day spent on the
way."""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import replace
from typing import TypeVar

from nora.domain.mobility import LabelResult, Stay, Trip, weekday_work_ms

K = TypeVar("K", bound=Hashable)

#: A stop no longer than this is a delivery, a lunch or an errand, and nobody's second office.
SHORT_STOP_MS = 3_600_000
#: A trip lasts from one stay to the next, so a phone that fell silent at a desk makes it hours
#: long. Only the time its distance takes at the pace of slow traffic, 12 km/h, is on the way.
_MS_PER_METRE = 300


def without_places_passed_through(
    labels: Mapping[K, LabelResult], stays: Mapping[K, Sequence[Stay]], *,
    every: Sequence[Stay], trips: Sequence[Trip], tz_name: str,
) -> dict[K, LabelResult]:
    """`labels` of one person's places, in which a workplace is none where, on the weekdays they
    come there, more of the working hours goes to the way and to short stops than to it. `every`
    is all their stays, those at no known place too."""
    found = dict(labels)
    on_the_way = [replace(trip, ended_ts=min(
        trip.ended_ts, trip.started_ts + int(trip.distance_m * _MS_PER_METRE))) for trip in trips]
    for key, label in labels.items():
        if label.kind != "work":
            continue
        here = weekday_work_ms(stays[key], tz_name)
        visits = {stay.started_ts for stay in stays[key]}
        stops = [stay for stay in every if stay.started_ts not in visits
                 and stay.ended_ts - stay.started_ts <= SHORT_STOP_MS]
        moving = weekday_work_ms([*on_the_way, *stops], tz_name)
        if sum(moving.get(day, 0) for day in here) > sum(here.values()):
            found[key] = replace(
                label, kind="unlabeled", confidence=0.0, most_recent_support_ts=None)
    return found
