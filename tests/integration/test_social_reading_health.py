"""What the status page is told of reading Instagram: read from Nora's own account, and never moved
by who is followed or who posted."""

from __future__ import annotations

from dataclasses import replace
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
TURNED_AWAY = Failed(FailureKind.BACK_OFF, "rejected")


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
    assert set(_said(reading)) == {"up"} and len(_said(reading)) >= 4, "a sign of life each round"
    assert reading.source.reads("story").count(OWN) == 2
    assert reading.source.reads("probe")[:3] == [ADA, BEA, OWN], "members first"


@pytest.mark.parametrize(("broken", "said"), [
    ({"stories": BROKEN}, "degraded"),
    ({"probes": replace(probe(), counts_available=False)}, "degraded"),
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
    for minutes in (10, 20):
        reading.clock.at(minutes=minutes)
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


async def test_a_login_that_waits_for_the_operator_is_out(reading) -> None:
    assert await reading.health.record(
        source="social.instagram", scope="", event="transition", outcome="locked",
        at_ms=int(reading.clock.now.timestamp() * 1000))
    poller = reading.poller()
    for minutes in (0, 10):
        reading.clock.at(minutes=minutes)
        await poller.tick()
    assert _said(reading) == ["unavailable"]


async def test_her_own_account_turned_away_never_costs_the_members_their_reads(reading) -> None:
    reading.source.pages[OWN] = TURNED_AWAY
    poller = reading.poller()
    for minutes in range(0, 48 * 60, 10):
        reading.clock.at(minutes=minutes)
        await poller.tick()
    asked = reading.source.reads("probe")
    assert min(asked.count(ADA), asked.count(BEA)) >= 8, "every 6 hours, as without the check"
    assert asked.count(OWN) <= 49, "no more than hourly, but for the second look"
    assert set(_said(reading)) == {"degraded"}


async def test_what_a_member_posts_or_hides_moves_nothing(reading) -> None:
    """Their story turned away, and the pause that brings, included."""
    poller = reading.poller()
    await poller.tick()
    reading.source.probes[ADA] = probe(marker=100, posts=0)
    reading.source.stories[ADA] = TURNED_AWAY
    reading.source.probes[BEA] = SILENT
    for hours, minutes in ((5, 50), (6, 0), (6, 10), (6, 20), (6, 30)):
        reading.clock.at(hours=hours, minutes=minutes)
        await poller.tick()
    assert "backed_off" in reading.transitions("")
    assert set(_said(reading)) == {"up"}


async def test_an_answer_stands_two_hours_where_the_next_read_has_to_wait(reading) -> None:
    poller = reading.poller(hourly_budget=100)
    await poller.tick()
    for minutes in (50, 70, 110, 130):
        reading.clock.at(minutes=minutes)
        # The members' reads took the whole hour's room.
        poller._spent.append((reading.clock.now, 100))
        await poller.tick()
    assert _said(reading) == ["up"] * 4
    assert reading.source.reads("probe").count(OWN) == 1
