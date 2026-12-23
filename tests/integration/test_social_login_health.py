"""What the social poller records of its login, driven tick by tick through the poller itself and
read back as the status read does (docs/design/web/status.md)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app import source_health
from nora.app.social_poller import SocialPoller
from nora.domain.social_stream import Failed, FailureKind, Page
from nora.domain.source_health import HealthTrack, PartNow, PartPast, RecordedPart, Stretch
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.testing import FakeSocialSubjectIndex
from nora.testing.stimuli import InMemorySourceHealthLog
from tests.integration.test_social_poller import (  # noqa: F401
    ADA,
    BEA,
    World,
    _db,
    probe,
    quiet,
    world,
)

MINUTE = 60_000
SILENCE = 5 * MINUTE
SOCIAL = RecordedPart("social", (HealthTrack("social.instagram"),), SILENCE, SILENCE)
UNANSWERED = Failed(FailureKind.UNAVAILABLE, "503")


@dataclass
class Login:
    world: World
    log: SqlSourceHealthLog
    history: SqlHealthHistory

    def poller(self, **settings: Any) -> SocialPoller:
        return self.world.poller(health=self.log, **settings)

    def ms(self, minute: float) -> int:
        return int(self.world.clock.start.timestamp() * 1000 + minute * MINUTE)

    async def tick(self, poller: SocialPoller, *minutes: float) -> None:
        for minute in minutes:
            self.world.clock.at(minutes=minute)
            await poller.tick()

    async def told(self) -> tuple[PartNow, PartPast]:
        now = int(self.world.clock.now.timestamp() * 1000)
        return ((await self.history.present((SOCIAL,), now_ms=now))["social"],
                await self.history.past(SOCIAL, since_ms=0, now_ms=now, limit=50))

    async def recorded(self, *events: str) -> list[str]:
        """The login's outcomes in the order they were written."""
        h = SOURCE_HEALTH.c
        async with self.world.engine.connect() as conn:
            return list(await conn.scalars(sa.select(h.outcome).where(
                h.source == "social.instagram", h.scope == "", h.event.in_(events),
            ).order_by(h.id)))

    async def ticks(self) -> list[str]:
        """The outcome of each tick's own reading."""
        return await self.recorded("poll")


@pytest.fixture
async def login(world: World) -> AsyncIterator[Login]:  # noqa: F811
    yield Login(world, SqlSourceHealthLog(world.engine), SqlHealthHistory(world.engine))
    async with world.engine.begin() as conn:
        await conn.execute(sa.delete(SOURCE_HEALTH))


async def test_each_tick_writes_one_reading_of_how_the_login_stands(login: Login) -> None:
    source = login.world.source
    quiet(login.world, ADA, BEA)
    poller = login.poller()
    await login.tick(poller, 0, 1)
    source.probes[ADA] = Failed(FailureKind.BACK_OFF, "upstream_rejected")
    await login.tick(poller, 6 * 60, 6 * 60 + 1)
    source.probes[ADA] = probe(posts=0)
    await login.tick(poller, 7 * 60)
    source.checkpointed = True
    await login.tick(poller, 14 * 60, 14 * 60 + 1)
    assert await login.ticks() == [
        "up", "up", "backed_off", "backed_off", "up", "halted", "halted"]


@pytest.mark.parametrize(("before", "after", "accounts"), [
    ({"ada": ADA}, {"ada": ADA, "bea": BEA}, {}),
    ({"ada": ADA, "bea": BEA}, {"ada": ADA}, {}),
    ({"ada": ADA}, {}, {}),
    ({}, {"ada": ADA}, {}),
    ({"ada": ADA}, {"ada": ADA}, {ADA: probe(posts=0, is_private=True, following=False)}),
    ({"ada": ADA}, {"ada": ADA}, {ADA: UNANSWERED}),
    ({"ada": ADA}, {"ada": ADA}, {ADA: Failed(FailureKind.NOT_FOUND, "404")}),
    ({"ada": ADA}, {"ada": ADA}, {ADA: Failed(FailureKind.UNAVAILABLE, "bad_target")}),
], ids=["linked", "unlinked", "last_one_unlinked", "first_one_linked", "turned_private",
        "never_answered", "unknown", "never_sent"])
async def test_nothing_one_person_does_changes_the_answer_while_the_bridge_works(
    login: Login, before: dict[str, str], after: dict[str, str], accounts: dict[str, Any],
) -> None:
    quiet(login.world, ADA, BEA)
    login.world.subjects = FakeSocialSubjectIndex({**before})
    poller = login.poller()
    await login.tick(poller, *range(0, 10, 2))
    login.world.subjects.igids = FakeSocialSubjectIndex({**after}).igids
    login.world.source.probes.update(accounts)
    await login.tick(poller, *range(10, 8 * 60, 3))
    assert await login.told() == (
        PartNow("ok", None, None, login.ms(0)),
        PartPast((), login.ms(0), int(login.world.clock.now.timestamp() * 1000)))


@pytest.mark.parametrize("due", [True, False], ids=["with_a_call_due", "with_nothing_due"])
async def test_a_bridge_that_dies_shows_at_once_and_never_reads_ok_again(
    login: Login, due: bool,
) -> None:
    quiet(login.world, ADA)
    login.world.subjects = FakeSocialSubjectIndex({"ada": ADA})
    poller = login.poller()
    await login.tick(poller, 0, 1, 2)
    calls = len(login.world.probes())

    async def dead() -> bool:
        return False

    login.world.source.healthy = dead  # type: ignore[method-assign]
    login.world.source.probes[ADA] = UNANSWERED
    begin = 6 * 60 if due else 3
    await login.tick(poller, *range(begin, begin + 120, 3))
    assert (len(login.world.probes()) > calls) is due
    assert set((await login.ticks())[3:]) == {"unavailable"}
    now, past = await login.told()
    assert (now.state, now.since_ms) == ("unavailable", login.ms(begin))
    assert past.stretches[0] == Stretch("unavailable", None, login.ms(begin), None)


async def test_a_restart_during_a_pause_leaves_one_stretch(login: Login) -> None:
    quiet(login.world, ADA, BEA)
    login.world.source.probes[ADA] = Failed(FailureKind.BACK_OFF, "upstream_rejected")
    await login.tick(login.poller(), 0, 2, 4)
    await login.tick(login.poller(), 6, 8, 10)
    now, past = await login.told()
    assert past.stretches == (Stretch("degraded", None, login.ms(0), None),)
    assert (now.state, now.since_ms) == ("degraded", login.ms(0))
    # The hand-moved clock hides a reading that the next one of the same moment replaces.
    assert (await login.recorded("poll", "transition")).count("up") == 1, "the first start's"


async def test_a_restart_with_a_stale_query_leaves_one_stretch_until_a_read_is_answered(
    login: Login,
) -> None:
    login.world.subjects = FakeSocialSubjectIndex({"ada": ADA})
    login.world.source.probes[ADA] = probe(posts=0)
    login.world.source.pages[ADA] = Failed(FailureKind.STALE_QUERY, "doc_id")
    await login.tick(login.poller(), 0, 2, 4)
    poller = login.poller()
    await login.tick(poller, 6, 8)
    assert (await login.recorded("poll", "transition")).count("up") == 1, "the first start's"
    assert (await login.told())[1].stretches == (
        Stretch("degraded", None, login.ms(0), None),)

    login.world.source.pages[ADA] = Page(items=(), next_cursor=None)
    await login.tick(poller, *range(10, 6 * 60 + 4, 4))
    await login.tick(login.poller(), 6 * 60 + 5)
    assert (await login.ticks())[-2:] == ["up", "up"], "a later restart does not bring it back"


async def test_a_store_that_hangs_does_not_hold_the_tick(
    world: World, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    class Hung(InMemorySourceHealthLog):
        async def record(self, **_: Any) -> bool:
            await asyncio.Event().wait()
            return True

    monkeypatch.setattr(source_health, "WRITE_TIMEOUT_SECONDS", 0.01)
    quiet(world, ADA, BEA)
    # The bound is the reading's own; this one only ends the test where that is missing.
    async with asyncio.timeout(30):
        await world.poller(health=Hung()).tick()
    assert world.probes() == [ADA, BEA], "the start's reading was lost and the reads were done"
    assert world.metrics.get("nora_errors_total", stage="source_health") == 2


async def test_a_reading_that_cannot_be_written_is_logged_without_its_detail(
    login: Login, caplog: pytest.LogCaptureFixture,
) -> None:
    login.world.source.probes[ADA] = Failed(FailureKind.BACK_OFF, "generated words of a service")
    poller = login.poller()
    async with login.world.engine.begin() as conn:
        await conn.execute(sa.text(
            "ALTER TABLE source_health ADD CONSTRAINT refuse CHECK (event = 'poll') NOT VALID"))
    try:
        with caplog.at_level(logging.DEBUG, logger="nora"):
            await poller.tick()
    finally:
        async with login.world.engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE source_health DROP CONSTRAINT refuse"))
    said = "\n".join(caplog.handler.format(record) for record in caplog.records)
    assert "source health row not written" in said and "generated words" not in said
    assert await login.ticks() == ["backed_off"]
