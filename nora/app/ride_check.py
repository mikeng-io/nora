"""Counts how often a guessed ride is right on the past trips of this installation, with the lines
its plugins know. It prints counts and nothing else, and writes nothing:

    python -c "from nora.app.ride_check import main; main()" CONFIG [days]
"""

from __future__ import annotations

import asyncio
import sys
import time
from bisect import bisect_left, bisect_right
from pathlib import Path

import sqlalchemy as sa

from nora.app.plugins import plugin_rail_lines
from nora.config import load
from nora.domain.mobility import RawFix
from nora.domain.presence import PresenceFix, WireState
from nora.domain.rollup import EventPosition
from nora.domain.time_text import HER_ZONE
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.mobility import SqlMobilityStore
from nora.infra.sql.schema import ROLLUP_FOLD_STATE
from nora.location import check_guesses

_PAGE = 5_000


async def past_trips(url: str, days: int) -> list[tuple[list[PresenceFix], bool]]:
    """Every trip of the last days by its positions, and whether the phone said that they drove."""
    engine = create_sql_engine(url)
    now = int(time.time() * 1000)
    begin = max(0, now - days * 86_400_000)
    out = []
    try:
        store = SqlMobilityStore(engine, tz_name=HER_ZONE.key)
        async with engine.connect() as conn:
            subjects = (await conn.execute(
                sa.select(ROLLUP_FOLD_STATE.c.subject_id).distinct())).scalars().all()
        for subject in subjects:
            # Each unit the person is in holds the trip.
            trips = {(t.started_ts, t.ended_ts): t
                     for t in await store.trips_for_subject(subject_id=subject)
                     if t.started_ts >= begin}.values()
            fixes = await _fixes(store, sorted({t.person_id for t in trips}), begin, now)
            times = [fix.ts for fix in fixes]
            for trip in trips:
                heard = fixes[bisect_left(times, trip.started_ts):
                              bisect_right(times, trip.ended_ts)]
                out.append(([PresenceFix(
                    circle_id="", person_id="", ts=fix.ts, lat=fix.lat, lng=fix.lng,
                    accuracy_m=0.0, wire_state=WireState.LIVE, recorded_at=fix.ts,
                ) for fix in heard], 2 * sum(fix.is_driving is True for fix in heard) > len(heard)))
    finally:
        await engine.dispose()
    return out


async def _fixes(
    store: SqlMobilityStore, person_ids: list[str], begin: int, now: int,
) -> list[RawFix]:
    """In order, one for each time: two circles may have received the same position."""
    found: dict[int, RawFix] = {}
    after = EventPosition(begin, 0)
    while person_ids and (page := await store.fixes_since(
            person_ids=person_ids, after=after, through_ms=now, limit=_PAGE)):
        for event in page:
            found.setdefault(event.fix.ts, event.fix)
        after = page[-1].position
    return [found[ts] for ts in sorted(found)]


def main() -> None:
    config, *days = sys.argv[1:]
    cfg = load(Path(config), require_secrets=False)
    url = cfg.credentials[cfg.store.database_url_env]
    trips = asyncio.run(past_trips(url, int((days or ["60"])[0])))
    for name, count in sorted(check_guesses(trips, plugin_rail_lines(cfg)).items()):
        print(name, count)
