"""The ride guessed in a silent stretch of a past trip, on the public door over the real stores."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from itertools import pairwise
from types import SimpleNamespace
from typing import Any

import pytest

from nora.app import ride_check
from nora.domain.presence import WireState
from nora.infra.sql import create_sql_engine
from nora.location import RailLine, RailStop
from nora.location.domain.rides import RideGuesser
from tests.web.past_days_world import HEADERS, NOW, WINDOW, World, build_world, hour

_SPOTS = ((1.0, 2.0), (1.02, 2.0), (1.04, 2.0))
_LINE = RailLine(
    name={"en": "Sample Line", "zh-Hant": "樣本綫", "zh-Hans": "样本线"}, colour="#112233",
    kmh=60.0, ways=tuple(pairwise(_SPOTS)),
    stops=tuple(RailStop(key, {"en": f"Station {key}"}, at)
                for key, at in zip("abc", _SPOTS, strict=True)))
_MINUTE = 1 / 60
#: On foot to station a, nothing for eight minutes, and on foot from station c.
_HEARD = ((9, (0.999, 2.0)), (9 + _MINUTE, _SPOTS[0]), (9 + 9 * _MINUTE, _SPOTS[2]),
          (9 + 10 * _MINUTE, (1.0405, 2.0)))


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


async def _world(engine: Any, *, railway: bool = True) -> tuple[World, str]:
    world = await build_world(engine, rides=RideGuesser((_LINE,)) if railway else None)
    trip = await world.trip("bob", hour(_HEARD[0][0]), hour(_HEARD[-1][0]), seen_by=())
    for at, spot in _HEARD:
        await world.fixes("bob", hour(at), hour(at), spot=spot)
    return world, trip


async def _trips(client: Any, path: str = "trips", **params: str) -> Any:
    response = await client.get(f"/v1/presence/{path}", params=params, headers=HEADERS)
    return (await response.json())["payload"]


async def test_a_ride_is_told_beside_the_positions_and_never_among_them(
    aiohttp_client: Any, engine: Any,
) -> None:
    world, key = await _world(engine)
    client = await aiohttp_client(world.app())
    trip = await _trips(client, f"trips/{key}")
    assert [(p["latitude"], p["longitude"]) for p in trip["line"]] == [at for _, at in _HEARD]
    (guess,) = trip["guesses"]
    assert (guess["kind"], guess["since"], guess["until"]) == (
        "rail", trip["line"][1]["taken_at"], trip["line"][2]["taken_at"])
    (ride,) = guess["rides"]
    assert (ride["line"]["zh-Hant"], ride["colour"]) == ("樣本綫", "#112233")
    assert [stop["name"]["en"] for stop in ride["stops"]] == ["Station a", "Station b", "Station c"]
    assert ride["path"] == [{"latitude": lat, "longitude": lng} for lat, lng in _SPOTS]
    # Whole days are drawn with it; a window that has no lines says nothing of it.
    assert (await _trips(client, date="2026-12-18"))["items"] == [trip]
    (listed,) = (await _trips(client, **WINDOW))["items"]
    assert (listed["line"], listed["guesses"]) == (None, None)


async def test_without_a_plugin_that_knows_the_railway_a_silence_stays_a_gap(
    aiohttp_client: Any, engine: Any,
) -> None:
    world, key = await _world(engine, railway=False)
    trip = await _trips(await aiohttp_client(world.app()), f"trips/{key}")
    assert (len(trip["line"]), trip["guesses"]) == (4, [])


@pytest.mark.parametrize("why", ["stopped_sharing", "left_the_circle", "paused_on_the_way"])
async def test_whoever_may_not_see_the_trip_is_told_no_guess(
    aiohttp_client: Any, engine: Any, why: str,
) -> None:
    world, key = await _world(engine)
    if why == "left_the_circle":
        world.circles["c1"] = frozenset({"alice", "carol"})
    elif why == "stopped_sharing":
        await world.shares("bob", WireState.SHARING_OFF, at=NOW)
    else:
        await world.shares("bob", WireState.SHARING_OFF, at=hour(9 + 3 * _MINUTE))
        await world.shares("bob", WireState.LIVE, at=hour(9 + 6 * _MINUTE))
    client = await aiohttp_client(world.app())
    assert await _trips(client, f"trips/{key}") is None
    assert (await _trips(client, date="2026-12-18"))["items"] == []


def test_the_check_on_past_trips_prints_counts_and_nothing_else(
    clean_pg_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """One trip on foot to station a, along the track in four and a half minutes, and on."""
    async def seed() -> None:
        engine = create_sql_engine(clean_pg_url)
        world = await build_world(engine)
        await world.trip("bob", hour(9), hour(9 + 8 * _MINUTE), seen_by=())
        rode = [(1.5 + n * 0.75, 1.0 + 0.04 * n / 6) for n in range(7)]
        for minute, lat in ((0, 0.999), *rode, (8, 1.041)):
            at = hour(9 + minute * _MINUTE)
            await world.fixes("bob", at, at, spot=(lat, 2.0))
        await engine.dispose()

    asyncio.run(seed())
    monkeypatch.setattr(ride_check, "load", lambda path, **_: SimpleNamespace(
        analytics=SimpleNamespace(tz_name="Asia/Hong_Kong"),
        store=SimpleNamespace(database_url_env="URL"), credentials={"URL": clean_pg_url}))
    monkeypatch.setattr(ride_check, "plugin_rail_lines", lambda cfg: (_LINE,))
    monkeypatch.setattr(sys, "argv", ["-c", "config.toml", "36500"])
    ride_check.main()
    assert capsys.readouterr().out.splitlines() == [
        "rail 1", "rail, guessed 1", "rail, passes within 300 m 1"]
