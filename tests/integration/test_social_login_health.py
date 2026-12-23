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
from aiohttp import web

from nora.app import source_health
from nora.app.social_poller import SocialPoller
from nora.domain.models import PersonRef
from nora.domain.social_stream import Failed, FailureKind, Page
from nora.domain.source_coverage import HEALTHY_OUTCOMES, CoverageReference, judge
from nora.domain.source_health import (
    OUTCOME_STATES,
    STATUS_SCOPE,
    HealthTrack,
    PartNow,
    PartPast,
    RecordedPart,
    Stretch,
)
from nora.infra.social.instagram_source import InstagramSocialSource
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.projection_time import _healthy
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.infra.sql.source_coverage import coverage_rows, latest_outcome
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.persons import Persons
from nora.policy import Conversation, Policy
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
SILENCE = 16 * MINUTE  # four ticks missed, at the slowest pace used here
SOCIAL = RecordedPart("social", (HealthTrack("social.instagram", STATUS_SCOPE),), SILENCE, SILENCE)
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

    async def ticks(self) -> list[str]:
        """The outcome of each tick's own reading."""
        h = SOURCE_HEALTH.c
        async with self.world.engine.connect() as conn:
            return list(await conn.scalars(sa.select(h.outcome).where(
                h.source == "social.instagram", h.event == "poll").order_by(h.id)))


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
    ({"ada": ADA, "bea": BEA}, {"ada": ADA, "bea": BEA}, {ADA: UNANSWERED}),
    ({"ada": ADA}, {"ada": ADA}, {ADA: Failed(FailureKind.NOT_FOUND, "404")}),
    ({"ada": ADA}, {"ada": ADA}, {ADA: Failed(FailureKind.UNAVAILABLE, "bad_target")}),
], ids=["linked", "unlinked", "last_one_unlinked", "first_one_linked", "turned_private",
        "one_of_two_never_answered", "unknown", "never_sent"])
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
    login.world.source.disconnected = True
    login.world.source.probes[ADA] = UNANSWERED
    begin = 6 * 60 if due else 3
    await login.tick(poller, *range(begin, begin + 120, 3))
    assert (len(login.world.probes()) > calls) is due
    assert set((await login.ticks())[3:]) == {"unavailable"}
    now, past = await login.told()
    assert (now.state, now.since_ms) == ("unavailable", login.ms(begin))
    assert past.stretches[0] == Stretch("unavailable", None, login.ms(begin), None)


@pytest.mark.parametrize(("session", "connected", "state"), [
    ("authenticated", False, "unavailable"), ("checkpointed", True, "unavailable"),
    ("logged_out", False, "unavailable"), ("authenticated", True, "unknown")])
async def test_a_day_of_reads_that_all_fail_never_reads_ok_whatever_the_bridge_says(
    login: Login, aiohttp_server: Any, session: str, connected: bool, state: str,
) -> None:
    """Over the bridge's own wire: a session stays signed in while its network is gone."""
    reads: list[str] = []

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"ok": True, "session": session, "connected": connected})

    async def fail(request: web.Request) -> web.Response:
        reads.append(request.path)
        return web.json_response({"error": {"code": "unavailable"}}, status=503)

    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/{rest:.*}", fail)
    server = await aiohttp_server(app)
    login.world.source = InstagramSocialSource(  # type: ignore[assignment]
        base_url=str(server.make_url("")).rstrip("/"))
    await login.tick(login.poller(), *range(0, 24 * 60, 10))
    assert bool(reads) is (session == "authenticated")
    said = {OUTCOME_STATES[outcome] for outcome in await login.ticks()}
    assert said == ({"unavailable"} if state == "unavailable" else set())
    now, past = await login.told()
    assert (now.state, now.since_ms) == (
        state, login.ms(0) if state == "unavailable" else None)
    assert len(past.stretches) == (state == "unavailable")


async def test_a_tick_whose_calls_all_went_unanswered_is_never_recorded_as_ok(
    login: Login,
) -> None:
    """The bridge is connected, so it may be the accounts: nobody can tell, and nothing is said."""
    for account in (ADA, BEA):
        login.world.source.probes[account] = UNANSWERED
    poller = login.poller(floor_minutes=1)
    await login.tick(poller, *range(0, 41, 4))
    assert len(login.world.probes()) == 22, "both were asked at every tick"
    assert await login.ticks() == []
    login.world.source.probes[ADA] = probe(posts=0)
    await login.tick(poller, 44)
    assert await login.ticks() == ["up"]


async def test_reads_that_all_fail_behind_a_connected_bridge_stop_reading_ok(
    login: Login,
) -> None:
    """The ticks between two tries make no call, and the bridge's word is not enough for them."""
    source = login.world.source
    for account in (ADA, BEA):
        source.probes[account] = UNANSWERED
    poller = login.poller()
    await login.tick(poller, *range(0, 24 * 60, 4))
    assert login.world.probes().count(ADA) == login.world.probes().count(BEA) > 40
    assert await login.ticks() == [], "nothing said it was well, and nothing that it was not"

    source.probes[ADA] = probe(posts=0)
    await login.tick(poller, *range(24 * 60, 25 * 60, 4))
    assert (await login.told())[0].state == "ok", "one answered read is enough"
    assert (await login.ticks())[0] == "up"


async def test_an_outage_behind_a_connected_bridge_ends_ok_at_the_reads_that_fail(
    login: Login,
) -> None:
    quiet(login.world, ADA, BEA)
    poller = login.poller()
    await login.tick(poller, 0, 4)
    for account in (ADA, BEA):
        login.world.source.probes[account] = UNANSWERED
    await login.tick(poller, *range(8, 24 * 60, 4))
    now, past = await login.told()
    assert (now.state, now.since_ms) == ("unknown", login.ms(6 * 60 - 4))
    assert past.stretches == (Stretch("unknown", None, login.ms(6 * 60 - 4), None),)


async def test_a_restart_in_an_outage_reads_ok_at_most_until_the_next_due_read(
    login: Login,
) -> None:
    for account in (ADA, BEA):
        login.world.source.probes[account] = UNANSWERED
    await login.tick(login.poller(), *range(0, 60, 4))
    assert await login.ticks() == []
    tried = len(login.world.probes())
    again, minute = login.poller(), 60
    while len(login.world.probes()) == tried:
        await login.tick(again, minute)
        minute += 4
    before = len(await login.ticks())
    await login.tick(again, *range(minute, minute + 12 * 60, 4))
    assert len(await login.ticks()) == before, "not one more after the read that failed"
    assert (await login.told())[0].state == "unknown"


async def test_a_read_that_is_due_and_not_afforded_withholds_ok(login: Login) -> None:
    quiet(login.world, ADA, BEA)
    poller = login.poller(hourly_budget=1)  # a probe costs two
    await login.tick(poller, 0, 4)
    assert login.world.probes() == [] and await login.ticks() == []


async def test_the_only_followed_account_never_answered_leaves_social_unknown(
    login: Login,
) -> None:
    """Nobody can tell its fault from the source's; followed by no other, it reads so."""
    login.world.subjects = FakeSocialSubjectIndex({"ada": ADA})
    login.world.source.probes[ADA] = UNANSWERED
    poller = login.poller()
    await login.tick(poller, *range(0, 121, 4))
    assert (await login.told())[0].state == "unknown"
    login.world.subjects.igids = {}
    await login.tick(poller, 124)
    assert (await login.told())[0].state == "ok", "with nobody to ask, nothing is failing"


async def test_a_tick_that_could_not_read_whom_to_ask_writes_nothing(login: Login) -> None:
    quiet(login.world, ADA, BEA)
    poller = login.poller()
    await login.tick(poller, 0)
    login.world.subjects.unavailable = True
    await login.tick(poller, *range(4, 41, 4))
    assert await login.ticks() == ["up"]
    now, _ = await login.told()
    assert (now.state, now.since_ms) == ("unknown", login.ms(0))


@pytest.mark.parametrize(("failing", "stale"), [
    ((), False), ((ADA,), False), ((ADA, BEA), False), ((), True),
], ids=["none_failing", "one_failing", "both_failing", "a_stale_query"])
async def test_the_status_readings_change_no_verdict_of_memory(
    login: Login, failing: tuple[str, ...], stale: bool,
) -> None:
    """A day through the poller: coverage, the condition matcher's question and the watermark
    say what they say without the readings, and a deadline nobody watched stays unknown."""
    room = Conversation("signal", frozenset({"room"}), frozenset("a"), primary_id="room",
                        unit="north")
    policy = Policy((room,), _by_id={("signal", "room"): room})
    persons = Persons({"a": PersonRef("a", "Member a")}, {("signal", "a"): "a"})
    login.log = SqlSourceHealthLog(login.world.engine, registration=SqlItemRegistration(
        RegistrationScope(policy, persons), RuntimeRevisions({}, policy, persons)))
    quiet(login.world, ADA, BEA)
    if stale:
        login.world.source.pages[ADA] = Failed(FailureKind.STALE_QUERY, "doc_id")
    poller = login.poller()
    await login.tick(poller, *range(0, 6 * 60, 10))
    login.world.source.probes.update(dict.fromkeys(failing, UNANSWERED))
    await login.tick(poller, *range(6 * 60, 24 * 60 + 1, 10))

    async def verdicts() -> list[Any]:
        said: list[Any] = []
        recorded = int(login.world.clock.now.timestamp() * 1000) + 24 * 60 * MINUTE
        async with login.world.engine.connect() as conn:
            for rule in ("deadline", "silence"):
                for begin, end in ((8, 20), (1, 5), (5, 23)):
                    asked = CoverageReference(
                        rule, (("social.instagram", ""),), login.ms(begin * 60),  # type: ignore[arg-type]
                        login.ms(end * 60), login.ms(end * 60), recorded, 15 * MINUTE)
                    rows = await coverage_rows(conn, asked, unit="north")
                    said.append((rule, begin, judge(asked, rows).state))
            said += [await latest_outcome(conn, "north", "social.instagram", "",
                                          through_ms=login.ms(hour * 60)) in HEALTHY_OUTCOMES
                     for hour in range(25)]
            said.append(await conn.scalar(sa.select(
                _healthy("north", "social.instagram", "", "up"))))
        return said

    with_them = await verdicts()
    assert ("deadline", 8, "unknown") in with_them
    async with login.world.engine.begin() as conn:
        gone = (await conn.scalars(sa.delete(SOURCE_HEALTH).where(
            SOURCE_HEALTH.c.event == "poll").returning(SOURCE_HEALTH.c.units))).all()
    assert len(gone) > 30 and not any(gone), "no unit is admitted to them"
    assert with_them == await verdicts()


async def test_a_restart_during_a_pause_leaves_one_stretch(login: Login) -> None:
    quiet(login.world, ADA, BEA)
    login.world.source.probes[ADA] = Failed(FailureKind.BACK_OFF, "upstream_rejected")
    await login.tick(login.poller(), 0, 2, 4)
    await login.tick(login.poller(), 6, 8, 10)
    now, past = await login.told()
    assert past.stretches == (Stretch("degraded", None, login.ms(0), None),)
    assert (now.state, now.since_ms) == ("degraded", login.ms(0))


async def test_a_restart_with_a_stale_query_leaves_one_stretch_until_a_read_is_answered(
    login: Login,
) -> None:
    login.world.subjects = FakeSocialSubjectIndex({"ada": ADA})
    login.world.source.probes[ADA] = probe(posts=0)
    login.world.source.pages[ADA] = Failed(FailureKind.STALE_QUERY, "doc_id")
    await login.tick(login.poller(), 0, 2, 4)
    poller = login.poller()
    await login.tick(poller, 6, 8)
    assert (await login.told())[1].stretches == (
        Stretch("degraded", None, login.ms(0), None),)

    login.world.source.pages[ADA] = Page(items=(), next_cursor=None)
    await login.tick(poller, *range(10, 6 * 60 + 4, 4))
    await login.tick(login.poller(), 6 * 60 + 5)
    assert (await login.ticks())[-2:] == ["up", "up"], "a later restart does not bring it back"


@pytest.mark.parametrize("ended_by", ["time", "an_operator"])
async def test_a_stale_query_ends_without_anybody_posting(login: Login, ended_by: str) -> None:
    quiet(login.world, ADA, BEA)
    begin = login.ms(-60 if ended_by == "an_operator" else -60 * 24 + 30)
    for scope, outcome, at in (("story", "stale_query", begin), ("", "cleared", begin + MINUTE)):
        if scope or ended_by == "an_operator":
            assert await login.log.record(source="social.instagram", scope=scope,
                                          event="transition", outcome=outcome, at_ms=at)
    await login.tick(login.poller(), 0, 28, 32)
    first = "up" if ended_by == "an_operator" else "stale_query"
    assert await login.ticks() == [first, first, "up"]
    assert login.world.source.reads("story") == []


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
