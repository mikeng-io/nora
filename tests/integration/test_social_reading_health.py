"""What the status page is told of reading Instagram: read from Nora's own account, and never moved
by who is followed or who posted."""

from __future__ import annotations

from typing import Any

import pytest

from nora.domain.social_stream import Account, Failed, FailureKind, Page
from tests.integration.test_social_poller import (  # noqa: F401 - fixtures
    ADA,
    BEA,
    _db,
    probe,
    quiet,
    story,
    world,
)

OWN = "9001"
BROKEN = Failed(FailureKind.STALE_QUERY, "stale_query")
SILENT = Failed(FailureKind.UNAVAILABLE, "unavailable")
WAITS = Failed(FailureKind.BACK_OFF, "rejected")


@pytest.fixture
def reading(world) -> Any:  # noqa: F811
    """A world whose login can be asked for its own account, and reads it well."""
    world.source.own = Account(OWN)
    world.source.probes[OWN] = probe(marker=0)
    world.source.stories[OWN] = story()
    world.source.pages[OWN] = Page(items=(), next_cursor=None)
    quiet(world, ADA, BEA)
    return world


def _said(world: Any) -> list[str]:  # noqa: F811
    return world.transitions("status")


async def test_reading_works_only_once_she_has_read(reading) -> None:
    reading.source.own = None
    poller = reading.poller()
    await poller.tick()
    assert _said(reading) == []
    reading.source.own = Account(OWN)
    reading.clock.at(minutes=10)
    await poller.tick()
    assert _said(reading) == ["up"]
    assert {row.event for row in reading.health.rows if row.scope == "status"} == {"poll"}, (
        "memory takes only a transition for what was watched")


async def test_her_own_account_is_read_once_an_hour_and_the_answer_stands_between(reading) -> None:
    poller = reading.poller()
    for minutes in (0, 10, 50, 60):
        reading.clock.at(minutes=minutes)
        await poller.tick()
    assert _said(reading) == ["up"] * 4
    assert reading.source.reads("story").count(OWN) == 2


@pytest.mark.parametrize(("broken", "said"), [
    ({"stories": BROKEN}, "degraded"),
    ({"probes": SILENT, "stories": SILENT, "pages": SILENT}, "unavailable"),
])
async def test_a_way_of_reading_that_broke_is_said_at_its_second_bad_answer(
    reading, broken, said,
) -> None:
    for kind, failure in broken.items():
        getattr(reading.source, kind)[OWN] = failure
    poller = reading.poller()
    await poller.tick()
    assert _said(reading) == []
    reading.clock.at(minutes=10)
    await poller.tick()
    reading.clock.at(minutes=20)
    await poller.tick()
    assert _said(reading) == [said, said]
    assert reading.source.reads("probe").count(OWN) == 2, "then it is asked hourly again"


async def test_a_login_that_is_out_is_said_without_a_read(reading) -> None:
    poller = reading.poller()
    await poller.tick()
    reading.source.own = None
    asked = len(reading.source.reads("probe"))
    for minutes in (10, 20):
        reading.clock.at(minutes=minutes)
        await poller.tick()
    assert _said(reading) == ["up", "unavailable"]
    assert len(reading.source.reads("probe")) == asked


async def test_a_pause_instagram_asked_for_stops_the_round_and_is_said(reading) -> None:
    reading.source.probes[OWN] = WAITS
    poller = reading.poller()
    await poller.tick()
    assert reading.source.reads("probe") == [OWN], "nobody else is asked"
    assert reading.transitions("")[-1] == "backed_off"
    for minutes in (5, 10):
        reading.clock.at(minutes=minutes)
        await poller.tick()
    assert _said(reading) == ["degraded"]


async def test_what_a_member_posts_or_hides_moves_nothing(reading) -> None:
    reading.source.probes[ADA] = probe(marker=100)
    reading.source.stories[ADA] = BROKEN
    reading.source.probes[BEA] = SILENT
    poller = reading.poller()
    for hours in (0, 6, 12):
        reading.clock.at(hours=hours, minutes=1)
        await poller.tick()
    assert _said(reading) == ["up"] * 3


async def test_a_read_the_hourly_limit_has_no_room_for_says_nothing(reading) -> None:
    await reading.poller(hourly_budget=3).tick()
    assert _said(reading) == []
    assert OWN not in reading.source.reads("probe")
