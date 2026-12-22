"""What the record says of each of Nora's parts, folded in Postgres: the state now, and the
stretches of the last days (docs/design/web/status.md)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.source_health import AdapterHealthRecorder
from nora.domain.ports import AdapterHealth
from nora.domain.source_health import HealthTrack, PartNow, RecordedPart, Stretch
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.health_history import HISTORY_MS, SqlHealthHistory
from nora.infra.sql.item_retention import prune_sources
from nora.infra.sql.schema import SOURCE_HEALTH
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.obs.metrics import Metrics
from tests.fakes import FakeClock

NOW = 1_790_000_000_000
MINUTE, HOUR, DAY = 60_000, 3_600_000, 86_400_000

BRIDGE = RecordedPart("platform.signal", (HealthTrack("signal"),), 5 * MINUTE, 5 * MINUTE)
POSITIONS = RecordedPart(
    "positions", (HealthTrack("presence", "c1"), HealthTrack("presence", "c2")),
    20 * MINUTE, 80 * MINUTE)
ACTIVITY = RecordedPart(
    "activity", (HealthTrack("activity.steam", None), HealthTrack("activity.discord", None)),
    5 * MINUTE, 5 * MINUTE, pooled=True)
SOCIAL = RecordedPart("social", (HealthTrack("social.instagram", None),), 40 * MINUTE, 40 * MINUTE)

Row = tuple[str, str, str, int]


@dataclass
class Record:
    engine: Any
    history: SqlHealthHistory

    async def write(self, rows: Iterable[Row]) -> None:
        """Readings as `(source, scope, outcome, minutes ago)`."""
        async with self.engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH), [
                {"source": source, "scope": scope, "event": "poll", "outcome": outcome,
                 "at_ms": NOW - ago * MINUTE, "detail": "never read"}
                for source, scope, outcome, ago in rows])

    async def bridge(self, *spans: tuple[str, int, int]) -> None:
        """A reading a minute of `(outcome, from, to)` in minutes ago, both included."""
        await self.write(("signal", "", outcome, ago)
                         for outcome, begin, end in spans for ago in range(begin, end - 1, -1))

    async def now(self, part: RecordedPart) -> PartNow:
        return (await self.history.present((part,), now_ms=NOW))[part.id]

    async def past(self, part: RecordedPart, *, since: int = 0, limit: int = 50) -> Any:
        return await self.history.past(part, since_ms=since, now_ms=NOW, limit=limit)

    async def told(self, part: RecordedPart) -> list[tuple[str, int, int | None]]:
        """The stretches as `(state, from, until)` in minutes ago."""
        return [(s.state, (NOW - s.from_ms) // MINUTE,
                 None if s.until_ms is None else (NOW - s.until_ms) // MINUTE)
                for s in (await self.past(part)).stretches]


@pytest.fixture
async def record(clean_pg_url: str) -> AsyncIterator[Record]:
    engine = create_sql_engine(clean_pg_url)
    try:
        yield Record(engine, SqlHealthHistory(engine))
    finally:
        await engine.dispose()


@pytest.mark.parametrize(("outcome", "state"), [
    ("up", "ok"), ("stale", "ok"), ("degraded", "degraded"), ("down", "unavailable"),
    ("unknown", "unknown"), ("never_heard_of", "unknown"),
])
async def test_each_reading_gives_its_state_now_and_in_the_past(
    record: Record, outcome: str, state: str,
) -> None:
    await record.bridge(("up", 60, 31), (outcome, 30, 11), ("up", 10, 0))
    assert (await record.now(BRIDGE)).state == "ok"
    assert await record.told(BRIDGE) == ([] if state == "ok" else [(state, 30, 10)])

    await record.write([("signal", "", outcome, 0)])
    async with record.engine.begin() as conn:  # the same part, its last ten minutes gone
        await conn.execute(sa.delete(SOURCE_HEALTH).where(
            SOURCE_HEALTH.c.at_ms > NOW - 11 * MINUTE, SOURCE_HEALTH.c.outcome == "up"))
        await conn.execute(sa.update(SOURCE_HEALTH).values(
            at_ms=SOURCE_HEALTH.c.at_ms + 11 * MINUTE).where(SOURCE_HEALTH.c.at_ms < NOW))
    now = await record.now(BRIDGE)
    assert (now.state, now.since_ms) == (state, None if state == "ok" else NOW - 19 * MINUTE)


@pytest.mark.parametrize("outcome", ["up", "stale", "degraded", "down", "unknown"])
async def test_silence_after_any_last_reading_is_unknown_now(record: Record, outcome: str) -> None:
    await record.bridge(("up", 30, 21), (outcome, 20, 10))
    now = await record.now(BRIDGE)
    told = await record.told(BRIDGE)
    since = 20 if outcome == "unknown" else 10
    assert (now.state, now.since_ms) == ("unknown", NOW - since * MINUTE)
    assert told[0] == ("unknown", since, None)


async def test_silence_in_the_past_ends_a_good_state_and_never_a_fault(record: Record) -> None:
    """A fault holds until the next reading, so a restart in the middle does not split it."""
    await record.bridge(("up", 100, 90), ("up", 80, 70), ("down", 69, 60), ("down", 40, 30),
                        ("up", 29, 0))
    assert await record.told(BRIDGE) == [("unavailable", 69, 29), ("unknown", 90, 80)]


async def test_a_few_missed_readings_are_no_silence(record: Record) -> None:
    await record.bridge(("up", 60, 30), ("up", 25, 5))
    assert await record.told(BRIDGE) == []
    assert (await record.now(BRIDGE)).state == "ok"


async def test_a_fault_is_dated_from_its_beginning_however_long_ago(record: Record) -> None:
    await record.write(("signal", "", "up", ago) for ago in range(20 * 1440 + 3, 20 * 1440, -1))
    await record.write(("signal", "", "down", ago) for ago in range(20 * 1440, -1, -4))
    now = await record.now(BRIDGE)
    assert (now.state, now.since_ms) == ("unavailable", NOW - 20 * DAY)


async def test_a_quiet_night_is_no_interruption_and_nine_hours_off_are_unknown(
    record: Record,
) -> None:
    """Through the recorder itself: connected, and nobody writes from midnight to eight."""
    clock = FakeClock((NOW - 24 * HOUR) / 1000)
    recorder = AdapterHealthRecorder(
        log=SqlSourceHealthLog(record.engine, clock=clock), metrics=Metrics(), clock=clock)

    async def hours(count: float, *, quiet_from: float = 0.0) -> None:
        for minute in range(int(count * 60)):
            await recorder.sample(AdapterHealth(
                "signal", connected=True, last_event_age_seconds=quiet_from + minute * 60))
            clock.advance(60)

    await hours(8)  # the last message came as it began; after 15 minutes the socket is `stale`
    clock.advance(9 * 3600)  # Nora is off
    await hours(7)
    past = await record.past(BRIDGE)
    assert [(s.state, (s.until_ms or 0) - s.from_ms) for s in past.stretches] == [
        ("unknown", 9 * HOUR + MINUTE)]
    assert (await record.now(BRIDGE)).state == "ok"


async def test_a_bridge_alone_and_down_stays_down_while_nora_records_it(record: Record) -> None:
    clock = FakeClock((NOW - 3 * HOUR) / 1000)
    recorder = AdapterHealthRecorder(
        log=SqlSourceHealthLog(record.engine, clock=clock), metrics=Metrics(), clock=clock)
    for _ in range(181):
        await recorder.sample(AdapterHealth("signal", connected=False))
        clock.advance(60)
    now = await record.now(BRIDGE)
    assert (now.state, now.since_ms) == ("unavailable", NOW - 3 * HOUR)


async def test_one_of_two_circles_failing_is_degraded_and_both_unavailable(
    record: Record,
) -> None:
    def circle(name: str, *spans: tuple[str, int, int]) -> list[Row]:
        return [("presence", name, outcome, ago)
                for outcome, begin, end in spans for ago in range(begin, end - 1, -5)]

    await record.write(circle("c1", ("ok", 200, 105), ("banned", 100, 45), ("ok", 40, 0)))
    await record.write(circle("c2", ("ok", 200, 85), ("banned", 80, 65), ("ok", 60, 0)))
    await record.write(circle("gone", ("unavailable", 200, 0)))
    past = await record.past(POSITIONS)
    assert past.stretches == (
        Stretch("degraded", "refused", NOW - 60 * MINUTE, NOW - 40 * MINUTE),
        Stretch("unavailable", "refused", NOW - 80 * MINUTE, NOW - 60 * MINUTE),
        Stretch("degraded", "refused", NOW - 100 * MINUTE, NOW - 80 * MINUTE),
    ), "a circle that is no longer read counts for nothing"


async def test_a_reason_is_given_only_when_every_failing_circle_gives_it(record: Record) -> None:
    await record.write([("presence", "c1", "banned", 5), ("presence", "c2", "unavailable", 5)])
    now = await record.now(POSITIONS)
    assert (now.state, now.reason) == ("unavailable", None)


async def test_a_circle_that_waits_out_a_refusal_is_still_down(record: Record) -> None:
    """The collector reads a refused circle again after an hour at the latest."""
    await record.write([("presence", c, "banned", ago) for c in ("c1", "c2") for ago in (90, 59)])
    assert (await record.now(POSITIONS)).state == "unavailable"


def _accounts(source: str, outcomes: dict[str, str], begin: int = 60, end: int = 1) -> list[Row]:
    return [(source, account, outcome, ago)
            for account, outcome in outcomes.items() for ago in range(begin, end - 1, -1)]


async def test_a_single_account_never_changes_the_activity_answer(record: Record) -> None:
    async def answer(alices: str) -> tuple[Any, Any]:
        async with record.engine.begin() as conn:
            await conn.execute(sa.delete(SOURCE_HEALTH))
        await record.write(_accounts("activity.steam", {"bob": "ok", "carol": "private_hidden"}))
        await record.write(_accounts("activity.steam", {"alice": "ok"}, 60, 31))
        await record.write(_accounts("activity.steam", {"alice": alices}, 30, 1))
        return await record.now(ACTIVITY), await record.past(ACTIVITY)

    seen = await answer("ok")
    assert seen[0].state == "ok" and seen[1].stretches == ()
    assert await answer("private_hidden") == seen
    assert await answer("unavailable") == seen


async def test_an_account_alone_that_is_not_answered_for_is_no_fault(record: Record) -> None:
    await record.write(_accounts("activity.steam", {"alice": "ok"}, 60, 31))
    await record.write(_accounts("activity.steam", {"alice": "unavailable"}, 30, 1))
    assert await record.told(ACTIVITY) == [("unknown", 30, None)]


async def test_one_activity_source_failing_is_degraded_and_both_unavailable(
    record: Record,
) -> None:
    both = {"alice": "ok", "bob": "ok"}
    failing = dict.fromkeys(both, "unavailable")
    await record.write(_accounts("activity.steam", both, 90, 61))
    await record.write(_accounts("activity.steam", failing, 60, 1))
    await record.write(_accounts("activity.discord", both, 90, 31))
    await record.write(_accounts("activity.discord", failing, 30, 1))
    assert await record.told(ACTIVITY) == [("unavailable", 30, None), ("degraded", 60, 30)]
    now = await record.now(ACTIVITY)
    assert (now.state, now.since_ms) == ("unavailable", NOW - 30 * MINUTE)


async def test_a_round_still_being_written_is_not_read(record: Record) -> None:
    await record.write(_accounts("activity.steam", {"alice": "ok", "bob": "unavailable",
                                                     "carol": "unavailable"}))
    await record.write([("activity.steam", who, "unavailable", 0) for who in ("bob", "carol")])
    assert (await record.now(ACTIVITY)).state == "ok"


async def test_the_social_login_and_its_broken_reads(record: Record) -> None:
    """Its scopes are one login. An operator's clearing and one read's recovery are no readings."""
    s = "social.instagram"
    await record.write([
        (s, "", "up", 200), (s, "", "halted", 190), (s, "", "cleared", 185), (s, "", "up", 180),
        (s, "", "backed_off", 160), (s, "", "up", 140), (s, "story", "stale_query", 120),
        (s, "", "stale_query", 118), (s, "items", "up", 110), (s, "", "stale_query", 100),
        (s, "", "up", 80), (s, "", "up", 60), (s, "", "up", 40), (s, "", "up", 20),
    ])
    assert await record.told(SOCIAL) == [
        ("degraded", 120, 80), ("degraded", 160, 140), ("unavailable", 190, 180)]


async def test_a_part_without_a_record_is_unknown_since_nobody_knows_when(record: Record) -> None:
    assert await record.now(BRIDGE) == PartNow("unknown", None, None, None)
    past = await record.past(BRIDGE)
    assert (past.stretches, past.since_ms, past.until_ms) == ((), NOW, NOW)


async def test_covers_moves_up_to_the_first_record_and_to_ninety_days(record: Record) -> None:
    await record.bridge(("up", 30, 0))
    assert (await record.past(BRIDGE, since=NOW - DAY)).since_ms == NOW - 30 * MINUTE
    assert (await record.past(BRIDGE, since=NOW - 10 * MINUTE)).since_ms == NOW - 10 * MINUTE

    await record.write([("signal", "", "down", 100 * 1440), ("signal", "", "up", 80 * 1440)])
    past = await record.past(BRIDGE, since=NOW - 200 * DAY)
    assert past.since_ms == NOW - HISTORY_MS
    assert past.stretches[-1] == Stretch(
        "unavailable", None, NOW - HISTORY_MS, NOW - 80 * DAY), "what began earlier is cut there"


async def test_since_inside_a_stretch_begins_the_stretch_there(record: Record) -> None:
    await record.bridge(("up", 60, 41), ("down", 40, 21), ("up", 20, 0))
    past = await record.past(BRIDGE, since=NOW - 30 * MINUTE)
    assert past.stretches == (
        Stretch("unavailable", None, NOW - 30 * MINUTE, NOW - 20 * MINUTE),)
    assert past.since_ms == NOW - 30 * MINUTE


async def test_more_stretches_than_fit_move_covers_to_the_oldest_one_told(record: Record) -> None:
    await record.write(("signal", "", "down" if ago % 4 == 0 else "up", ago)
                       for ago in range(40, -1, -1))
    past = await record.past(BRIDGE, limit=3)
    assert [(NOW - s.from_ms) // MINUTE for s in past.stretches] == [0, 4, 8]
    assert past.since_ms == NOW - 8 * MINUTE


async def test_after_the_sweep_nothing_is_claimed_of_what_it_removed(record: Record) -> None:
    await record.write(("signal", "", "down" if day == 5 else "up", day * 1440 + minute)
                       for day in range(8, -1, -1) for minute in (4, 0))
    assert (await record.now(BRIDGE)).recorded_since_ms == NOW - 8 * DAY - 4 * MINUTE

    await prune_sources(record.engine, {"source_health": 3}, None,
                        now=datetime.fromtimestamp(NOW / 1000, UTC) + timedelta(seconds=1))

    kept = NOW - 2 * DAY - 4 * MINUTE
    assert (await record.now(BRIDGE)).recorded_since_ms == kept
    past = await record.past(BRIDGE)
    assert past.since_ms == kept
    assert all(s.from_ms >= kept for s in past.stretches)


async def test_the_reads_take_as_many_statements_however_much_is_recorded(
    record: Record,
) -> None:
    said: list[str] = []
    sa.event.listen(record.engine.sync_engine, "before_cursor_execute",
                    lambda _c, _cur, statement, *_: said.append(statement))

    async def count(*parts: RecordedPart) -> tuple[int, int]:
        said.clear()
        await record.history.present(parts, now_ms=NOW)
        listed = len(said)
        await record.past(parts[-1])
        return listed, len(said) - listed

    await record.write([("signal", "", "up", 1), ("activity.steam", "alice", "ok", 1)])
    few = await count(BRIDGE)
    await record.write(_accounts("activity.steam", {f"a{n}": "ok" for n in range(12)}, 900, 1))
    await record.write(_accounts("activity.discord", {f"a{n}": "ok" for n in range(12)}, 900, 1))
    await record.write(("presence", c, "unavailable", ago * 1440)
                       for c in ("c1", "c2") for ago in range(89))
    assert few == (1, 2)
    assert await count(BRIDGE, POSITIONS, SOCIAL, ACTIVITY) == few
