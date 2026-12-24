"""How often a guessed ride is right, asked of trips whose positions are known: hide those in the
middle, guess, and compare. It prints counts and nothing else, and writes nothing.

    uv run python -m scripts.measure_ride_guesses [days]

It reads the installation that the configuration names, with the lines its plugins know.
"""

from __future__ import annotations

import asyncio
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from itertools import pairwise
from statistics import median

import sqlalchemy as sa

from nora.app.plugins import plugin_rail_lines
from nora.config import load
from nora.domain.presence import PresenceFix, WireState
from nora.infra.sql.engine import create_sql_engine
from nora.location import RailLine
from nora.location.domain.rides import NEAR_M, ON_TRACK_M, SILENT_MS, RideGuesser, metres, off_path

#: How near the drawn ride must pass to what was received.
CLOSE_M = 300.0
_TRIPS = sa.text("""
SELECT t.id, f.ts, f.lat, f.lng, f.is_driving
  FROM presence_trips t JOIN rollup_build b ON b.id = t.build_id AND b.status = 'current'
  JOIN presence_fixes f ON f.person_id = t.person_id AND f.ts BETWEEN t.started_ts AND t.ended_ts
 WHERE t.state = 'live' AND t.started_ts > (extract(epoch FROM now()) - :days * 86400) * 1000
   AND f.wire_state = 'live' AND f.accuracy_m <= 100
 ORDER BY t.id, f.ts""")


def _spot(fix: PresenceFix) -> tuple[float, float]:
    return fix.lat, fix.lng


def _closest(trip: Sequence[PresenceFix], stations: Sequence[tuple[float, float]]) -> int:
    """Where a trip came closest to the first station that it came near, or its last position."""
    for fix in trip:
        station = min(stations, key=lambda at: metres(_spot(fix), at))
        if metres(_spot(fix), station) <= NEAR_M:
            return min(range(len(trip)), key=lambda i: metres(_spot(trip[i]), station))
    return len(trip) - 1


def check(
    trips: Iterable[tuple[Sequence[PresenceFix], bool]], lines: Sequence[RailLine],
) -> Counter[str]:
    """Over trips with whether the phone said that they drove, counts by what each trip was."""
    guesser, out = RideGuesser(lines), Counter[str]()
    stations = [stop.at for line in lines for stop in line.stops]
    tracks = [[p for way in line.ways for p in way] for line in lines]
    for trip, driving in trips:
        if any(b.ts - a.ts >= SILENT_MS for a, b in pairwise(trip)):
            continue
        first, last = _closest(trip, stations), len(trip) - 1 - _closest(trip[::-1], stations)
        hidden = [_spot(fix) for fix in trip[first + 1:last]]
        if len(hidden) < 3:
            continue
        along = max(sum(off_path(p, track) <= ON_TRACK_M for p in hidden) / len(hidden)
                    for track in tracks)
        kind = "rail" if along >= 0.9 else "road" if driving and along < 0.5 else None
        if kind is None:
            continue
        out[kind] += 1
        for guess in guesser.guesses([*trip[:first + 1], *trip[last:]]):
            out[f"{kind}, guessed"] += 1
            path = [p for ride in guess.rides for p in ride.path]
            out[f"{kind}, passes within {CLOSE_M:.0f} m"] += median(
                off_path(p, path) for p in hidden) <= CLOSE_M
    return out


async def _read(url: str, days: int) -> list[tuple[list[PresenceFix], bool]]:
    engine = create_sql_engine(url)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SET TRANSACTION READ ONLY"))
            rows = (await conn.execute(_TRIPS, {"days": days})).all()
    finally:
        await engine.dispose()
    trips: dict[int, dict[int, tuple[PresenceFix, bool]]] = {}
    for r in rows:
        trips.setdefault(r.id, {}).setdefault(r.ts, (PresenceFix(
            circle_id="", person_id="", ts=r.ts, lat=r.lat, lng=r.lng, accuracy_m=0.0,
            wire_state=WireState.LIVE, recorded_at=r.ts), bool(r.is_driving)))
    return [([fix for fix, _ in one.values()],
             2 * sum(drove for _, drove in one.values()) > len(one)) for one in trips.values()]


def main() -> int:
    cfg = load()
    url = cfg.credentials[cfg.store.database_url_env]
    found = check(asyncio.run(_read(url, int((sys.argv[1:] or ["60"])[0]))),
                  plugin_rail_lines(cfg))
    for name, count in sorted(found.items()):
        print(name, count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
