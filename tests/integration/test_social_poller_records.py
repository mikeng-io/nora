"""What the social poller records of its login and its queries, over a restart and over a database
that hangs."""

from __future__ import annotations

import asyncio
from typing import Any

from nora.app import source_health
from nora.domain.social_stream import Failed, FailureKind, Page
from nora.testing.source_health import InMemorySourceHealthLog
from tests.integration.test_social_poller import (  # noqa: F401 - fixtures
    ADA,
    BEA,
    _db,
    frame,
    held,
    probe,
    quiet,
    story,
    world,
)


async def test_a_stale_query_ends_with_the_first_read_that_works_after_a_restart(world) -> None:  # noqa: F811
    quiet(world, BEA)
    world.source.probes[ADA] = probe(marker=100)
    world.source.stories[ADA] = Failed(FailureKind.STALE_QUERY, "stale_query")
    world.source.pages[ADA] = Page(items=(), next_cursor=None)
    await world.poller().tick()
    assert world.transitions("story") == ["stale_query"]

    # Seen stale again an hour before the restart, so the mark is fresh when she is next due.
    world.clock.at(hours=5)
    assert await world.health.record(
        source="social.instagram", scope="story", event="transition", outcome="stale_query",
        at_ms=int(world.clock.now.timestamp() * 1000))
    world.source.stories[ADA] = story(frame("a1", world.clock))
    held(world, "a1")
    restarted = world.poller()
    world.clock.at(hours=6, minutes=1)
    await restarted.tick()
    assert world.probes().count(ADA) == 2
    assert world.source.reads("story") == [ADA], "a restart does not try it again sooner"
    world.clock.at(hours=13)
    await restarted.tick()
    assert world.source.reads("story") == [ADA, ADA]
    assert world.transitions("story") == ["stale_query", "stale_query", "up"]

    world.source.probes[ADA] = probe(marker=200)
    world.clock.at(hours=20)
    await world.poller().tick()
    assert world.source.reads("story") == [ADA, ADA, ADA]
    assert world.transitions("story")[2:] == ["up"], "it is said once"


async def test_a_record_of_the_login_that_hangs_does_not_hold_the_reads(
    world, monkeypatch,  # noqa: F811
) -> None:
    class Hung(InMemorySourceHealthLog):
        async def record(self, **_: Any) -> bool:
            await asyncio.Event().wait()
            return True

    monkeypatch.setattr(source_health, "WRITE_TIMEOUT_SECONDS", 0.01)
    quiet(world, ADA, BEA)
    # The bound is the record's own; this one only ends the test where that is missing.
    async with asyncio.timeout(10):
        await world.poller(health=Hung()).tick()
    assert world.probes() == [ADA, BEA]
    assert world.metrics.get("nora_errors_total", stage="source_health") == 1
