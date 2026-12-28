"""What the record says of each of Nora's parts, folded in Postgres: the state now, and the
stretches of the last days (docs/design/web/status.md)."""

from __future__ import annotations

import asyncio
import importlib
import logging
import random
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from nora.app import status_api
from nora.app.source_health import AdapterHealthRecorder
from nora.domain.ports import AdapterHealth
from nora.domain.source_health import STATUS_SCOPE, HealthTrack, PartNow, RecordedPart, Stretch
from nora.infra.sql import health_history
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.health_history import HISTORY_MS, LOOK_BACK_MS, SqlHealthHistory
from nora.infra.sql.history import CAPTURE_SETTING
from nora.infra.sql.item_retention import prune_sources
from nora.infra.sql.migrations_runner import alembic_config
from nora.infra.sql.schema_source_health import SOURCE_HEALTH, SOURCE_HEALTH_STRETCH
from nora.infra.sql.snapshot_at import _rebuild_derived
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
    "activity",
    tuple(HealthTrack(f"activity.{name}", STATUS_SCOPE) for name in ("steam", "discord")),
    5 * MINUTE, 5 * MINUTE)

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

    async def forget(self) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(sa.delete(SOURCE_HEALTH))
            await conn.execute(sa.delete(SOURCE_HEALTH_STRETCH))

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


async def test_that_nothing_was_asked_yet_is_told_for_as_long_as_it_is_said(
    record: Record,
) -> None:
    await record.bridge(("up", 60, 41), ("not_asked", 40, 31), ("unknown", 30, 30),
                        ("down", 27, 21), ("not_asked", 20, 0))
    now = await record.now(BRIDGE)
    assert (now.state, now.reason, now.since_ms) == ("unknown", "not_asked", NOW - 20 * MINUTE)
    assert [(s.state, s.reason, (NOW - s.from_ms) // MINUTE)
            for s in (await record.past(BRIDGE)).stretches] == [
        ("unknown", "not_asked", 20), ("unavailable", None, 27), ("unknown", None, 30),
        ("unknown", "not_asked", 40)]

    await record.forget()  # she stopped, so nobody knows any more that nothing was asked
    await record.bridge(("not_asked", 40, 10))
    now = await record.now(BRIDGE)
    assert (now.state, now.reason) == ("unknown", None)


async def test_what_is_not_known_of_one_track_is_no_reason_for_one_that_fails(
    record: Record,
) -> None:
    await record.write(("activity.steam", STATUS_SCOPE, "not_asked", ago) for ago in (2, 1, 0))
    await record.write(("activity.discord", STATUS_SCOPE, "unavailable", ago) for ago in (2, 1, 0))
    now = await record.now(ACTIVITY)
    assert (now.state, now.reason) == ("degraded", None)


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

    await record.forget()  # the same part, and nothing came after
    await record.bridge(("up", 49, 20), (outcome, 19, 0))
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


async def test_a_state_older_than_the_look_back_has_no_date_and_its_interruption_has(
    record: Record,
) -> None:
    await record.write(("signal", "", "up", ago) for ago in range(20 * 1440 + 3, 20 * 1440, -1))
    await record.write(("signal", "", "down", ago) for ago in range(20 * 1440, -1, -4))
    now = await record.now(BRIDGE)
    assert (now.state, now.since_ms) == ("unavailable", None)
    assert now.recorded_since_ms == NOW - 20 * DAY - 3 * MINUTE
    assert (await record.past(BRIDGE)).stretches == (
        Stretch("unavailable", None, NOW - 20 * DAY, None),)


async def test_a_state_inside_the_look_back_is_dated_as_its_interruption_is(
    record: Record,
) -> None:
    ago = LOOK_BACK_MS // MINUTE - 1
    await record.bridge(("up", ago + 5, ago + 1), ("down", ago, 0))
    now = await record.now(BRIDGE)
    assert now.since_ms == NOW - ago * MINUTE == (await record.past(BRIDGE)).stretches[0].from_ms


async def test_a_part_silent_for_longer_than_the_look_back_is_unknown(record: Record) -> None:
    await record.write(("signal", "", "up", 5 * 1440 + ago) for ago in range(9))
    now = await record.now(BRIDGE)
    assert (now.state, now.since_ms) == ("unknown", None)
    assert await record.told(BRIDGE) == [("unknown", 5 * 1440, None)]


async def test_of_two_readings_at_one_moment_the_last_written_counts(record: Record) -> None:
    await record.write([("signal", "", "up", 2), ("signal", "", "up", 1), ("signal", "", "down", 1),
                        ("signal", "", "down", 0), ("signal", "", "up", 0)])
    assert await record.told(BRIDGE) == [("unavailable", 1, 0)]
    assert (await record.now(BRIDGE)).state == "ok"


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


def _rounds(
    source: str, outcome: str, begin: int, end: int, scope: str = STATUS_SCOPE,
) -> list[Row]:
    return [(source, scope, outcome, ago) for ago in range(begin, end - 1, -1)]


@pytest.mark.parametrize("theirs", ["ok", "private_hidden", "unavailable"])
async def test_the_rows_of_accounts_say_nothing_of_the_activity_part(
    record: Record, theirs: str,
) -> None:
    await record.write(_rounds("activity.steam", theirs, 90, 0, "an-account"))
    assert await record.now(ACTIVITY) == PartNow("unknown", None, None, None)
    await record.write(_rounds("activity.steam", "ok", 60, 0))
    now = await record.now(ACTIVITY)
    assert (now.state, now.recorded_since_ms) == ("ok", NOW - 60 * MINUTE)
    past = await record.past(ACTIVITY)
    assert (past.stretches, past.since_ms) == ((), NOW - 60 * MINUTE)


async def test_one_activity_source_failing_is_degraded_and_both_unavailable(
    record: Record,
) -> None:
    for source, failed in (("activity.steam", 60), ("activity.discord", 30)):
        await record.write(_rounds(source, "ok", 90, failed + 1))
        await record.write(_rounds(source, "refused", failed, 1))
    assert (await record.past(ACTIVITY)).stretches == (
        Stretch("unavailable", "refused", NOW - 30 * MINUTE, None),
        Stretch("degraded", "refused", NOW - 60 * MINUTE, NOW - 30 * MINUTE))
    now = await record.now(ACTIVITY)
    assert (now.state, now.since_ms) == ("unavailable", NOW - 30 * MINUTE)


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


async def _read_rows(
    record: Record, parts: tuple[RecordedPart, ...], **only: Any,
) -> tuple[int, int]:
    """How many statements the list takes, and how many rows of the record it reads."""
    said: list[tuple[str, Any]] = []

    def note(_conn: Any, _cursor: Any, statement: str, parameters: Any, *_: Any) -> None:
        said.append((statement, parameters))

    sa.event.listen(record.engine.sync_engine, "before_cursor_execute", note)
    try:
        await record.history.present(parts, now_ms=NOW, **only)
    finally:
        sa.event.remove(record.engine.sync_engine, "before_cursor_execute", note)
    async with record.engine.connect() as conn:
        # A table of a few rows is read whole; what counts is what the index is asked for.
        await conn.execute(sa.text("SET LOCAL enable_seqscan = off"))
        plans = [(await conn.exec_driver_sql(f"EXPLAIN (ANALYZE, FORMAT JSON) {text}", values))
                 .scalar_one() for text, values in said]

    def scanned(node: dict[str, Any]) -> int:
        own = (node["Actual Rows"] + node.get("Rows Removed by Filter", 0)) * node["Actual Loops"] \
            if node.get("Relation Name") in ("source_health", "source_health_stretch") else 0
        return int(own) + sum(scanned(child) for child in node.get("Plans", ()))

    return len(said), sum(scanned(plan[0]["Plan"]) for plan in plans)


async def test_the_list_costs_the_same_when_every_part_failed_for_ninety_days(
    record: Record,
) -> None:
    parts = (BRIDGE, POSITIONS, ACTIVITY)
    tracks = [(track.source, track.scope) for part in parts for track in part.tracks]

    async def cost(outcome: str, days: int) -> tuple[int, int]:
        await record.forget()
        await record.write((source, scope, outcome, ago) for source, scope in tracks
                           for ago in range(days * 1440 - 20, -1, -20))
        async with record.engine.connect() as conn:
            auto = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await auto.execute(sa.text("VACUUM ANALYZE source_health_stretch"))
        return await _read_rows(record, parts)

    well = await cost("stale", 2)
    failed = await cost("unavailable", 90)
    assert well[0] == failed[0] == 1
    assert 0 < failed[1] <= well[1] * 1.1, "no more rows, and there are 45 times as many"
    assert {(now.state, now.since_ms) for now in
            (await record.history.present(parts, now_ms=NOW)).values()} == {("unavailable", None)}


async def test_a_state_alone_reads_as_much_however_often_positions_were_read(
    record: Record,
) -> None:
    """They are read more often while somebody drives, and the time an answer takes would say so."""
    tracks = [(track.source, track.scope) for track in POSITIONS.tracks]

    async def cost(a_day: int, faults: int = 0) -> tuple[tuple[int, int], int]:
        await record.forget()
        async with record.engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH), [
                {"source": source, "scope": scope, "event": "poll",
                 "outcome": "unavailable" if 0 < number <= 20 * faults and number % 20 == 0
                 else "ok", "at_ms": NOW - number * (DAY // a_day), "detail": ""}
                for source, scope in tracks for number in range(a_day - 1, -1, -1)])
        async with record.engine.connect() as conn:
            auto = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await auto.execute(sa.text("VACUUM ANALYZE source_health_stretch"))
        alone = await _read_rows(record, (POSITIONS,), state_only=("positions",))
        return alone, (await _read_rows(record, (POSITIONS,)))[1]

    (still, whole), (driving, whole_driving) = await cost(1_440), await cost(17_280)
    assert still == driving == (1, len(tracks)), "one statement, one stretch a track"
    assert whole == whole_driving, "and so does the whole read, while the answer is the same"
    changing, whole_changing = await cost(1_440, faults=30)
    assert changing == still and whole_changing > 10 * whole, "only the whole read tells of faults"


async def test_a_state_alone_is_the_state_of_the_whole_read(record: Record) -> None:
    """300 random records: gaps, faults, ties, tracks without a reading and readings to come."""
    dice = random.Random(20_261_223)
    outcomes = ("up", "ok", "stale", "degraded", "down", "unavailable", "empty_circle", "banned",
                "refused", "unknown", "cleared", "never heard of")
    parts, rows = [], []
    for number in range(300):
        tracks = tuple(HealthTrack(f"part{number}", f"c{n}") for n in range(dice.randint(1, 3)))
        silence = dice.randint(1, 60)
        parts.append(RecordedPart(f"part{number}", tracks, silence * MINUTE,
                                  (silence + dice.randint(0, 90)) * MINUTE))
        reach = dice.choice((10, 90, 3_000))
        rows += [(track.source, track.scope, dice.choice(outcomes), dice.randint(-3, reach))
                 for track in tracks for _ in range(dice.choice((0, 1, 2, 8)))]
    await record.write(rows)
    seen = set()
    for begin in range(0, len(parts), 30):
        some = parts[begin:begin + 30]
        whole = await record.history.present(some, now_ms=NOW)
        alone = await record.history.present(
            some, now_ms=NOW, state_only=[part.id for part in some])
        assert alone == {part: PartNow(now.state) for part, now in whole.items()}
        seen |= {now.state for now in whole.values()}
    assert seen == {"ok", "degraded", "unavailable", "unknown"}


async def test_the_interruptions_take_one_statement_whatever_the_part(record: Record) -> None:
    said: list[str] = []
    sa.event.listen(record.engine.sync_engine, "before_cursor_execute",
                    lambda _c, _cur, statement, *_: said.append(statement))
    for part in (BRIDGE, POSITIONS, ACTIVITY):
        await record.past(part)
    assert len(said) == 3


async def test_a_reading_that_cannot_be_written_is_logged_without_its_detail(
    record: Record, caplog: pytest.LogCaptureFixture,
) -> None:
    async with record.engine.begin() as conn:
        await conn.execute(sa.text(
            "ALTER TABLE source_health ADD CONSTRAINT refuse CHECK (event <> 'poll') NOT VALID"))
    try:
        with caplog.at_level(logging.DEBUG, logger="nora"):
            assert not await SqlSourceHealthLog(record.engine).record(
                source="signal", scope="", event="poll", outcome="down", at_ms=NOW,
                detail="generated words of a service")
    finally:
        async with record.engine.begin() as conn:
            await conn.execute(sa.text("ALTER TABLE source_health DROP CONSTRAINT refuse"))
    said = "\n".join(caplog.handler.format(line) for line in caplog.records)
    assert "source health row not written" in said and "generated words" not in said


def _every_reading(parts: tuple[RecordedPart, ...], **_: Any) -> Any:
    """What the fold is given when no stretch is kept: every reading there is."""
    h = SOURCE_HEALTH.c
    return sa.union_all(*(sa.select(
        sa.literal(number).label("track"), sa.literal(part.id).label("part"),
        sa.literal(part.silence_ms, sa.BigInteger).label("silence_ms"),
        sa.literal(part.stands_ms, sa.BigInteger).label("stands_ms"), h.at_ms, h.id, h.outcome,
        sa.false().label("goes_on"),
    ).where(h.source == track.source, h.scope == track.scope, h.outcome != "cleared")
        for part in parts for number, track in enumerate(part.tracks))).subquery()


def _a_random_record(chance: random.Random, days: int) -> list[Row]:
    """Faults, silences, readings of one moment and an operator's acts, of two circles."""
    rows = []
    for scope in ("c1", "c2"):
        ago, outcome = days * 24 * 60, "ok"
        while ago > 0:
            if chance.random() < .02:
                outcome = chance.choice(
                    ["ok", "ok", "unavailable", "degraded", "rate_limited", "cleared", "banned"])
            rows.append(("presence", scope, outcome, ago))
            ago -= chance.choice([0, 1, 2, 5] if chance.random() > .004 else [6, 95, 400])
    return rows


async def _all_told(record: Record) -> Any:
    since = NOW - 5 * DAY  # inside the record, so that something was entered before it
    return (await record.past(POSITIONS, limit=900), await record.now(POSITIONS),
            await record.past(POSITIONS, since=since, limit=900))


@pytest.mark.parametrize("seed", range(4))
async def test_the_stretches_tell_what_every_reading_tells(
    record: Record, monkeypatch: pytest.MonkeyPatch, seed: int,
) -> None:
    await record.write(_a_random_record(random.Random(seed), 6))
    short = await _all_told(record)
    monkeypatch.setattr(health_history, "_readings", _every_reading)
    assert len(short[0].stretches) > 20
    assert short == await _all_told(record)


@pytest.mark.parametrize("at_once", [True, False])
async def test_readings_that_come_late_tell_the_same(
    record: Record, monkeypatch: pytest.MonkeyPatch, at_once: bool,
) -> None:
    """A clock set back, or a change dated when it began: the order of writing is any."""
    chance = random.Random(11)
    rows = _a_random_record(chance, 1)
    for begin in range(0, len(rows), 40):
        late = rows[begin:begin + 40]
        chance.shuffle(late)
        rows[begin:begin + 40] = late
    for batch in [rows] if at_once else [[row] for row in rows]:
        await record.write(batch)
    short = await _all_told(record)
    monkeypatch.setattr(health_history, "_readings", _every_reading)
    assert len(short[0].stretches) > 5
    assert short == await _all_told(record)


@pytest.mark.parametrize("seed", range(6))
async def test_several_readings_of_one_moment_that_come_late_tell_the_same(
    record: Record, monkeypatch: pytest.MonkeyPatch, seed: int,
) -> None:
    chance = random.Random(seed)
    for _ in range(80):
        await record.write([("signal", "", chance.choice(["up", "down", "degraded"]),
                             chance.randint(0, 12))])
    short = await record.past(BRIDGE), await record.now(BRIDGE)
    monkeypatch.setattr(health_history, "_readings", _every_reading)
    assert short == (await record.past(BRIDGE), await record.now(BRIDGE))


async def _stretches(record: Record) -> list[tuple[str, str, str, int, int]]:
    s = SOURCE_HEALTH_STRETCH.c
    async with record.engine.connect() as conn:
        return [tuple(row) for row in await conn.execute(sa.select(
            s.source, s.scope, s.outcome, s.from_ms, s.until_ms,
        ).order_by(s.source, s.scope, s.from_ms, s.id))]


async def test_a_day_of_the_same_answer_is_one_row_and_a_silence_parts_it(record: Record) -> None:
    await record.bridge(("up", 1440, 100), ("up", 94, 50), ("down", 49, 49), ("up", 48, 0))
    assert [(outcome, (NOW - begin) // MINUTE, (NOW - end) // MINUTE)
            for *_, outcome, begin, end in await _stretches(record)] == [
        ("up", 1440, 100), ("up", 94, 50), ("down", 49, 49), ("up", 48, 0)]


async def test_a_late_reading_that_says_the_same_leaves_its_stretch_alone(record: Record) -> None:
    """Folding a stretch of ninety days again takes half a second."""
    await record.bridge(("up", 60, 0))

    async def ids() -> list[int]:
        async with record.engine.connect() as conn:
            return list(await conn.scalars(sa.select(SOURCE_HEALTH_STRETCH.c.id)))

    before = await ids()
    await record.bridge(("down", -1, -1))
    await record.write([("signal", "", "up", 30)])
    assert before[0] in await ids()


async def test_the_sweep_cuts_a_stretch_at_the_age_of_the_readings(record: Record) -> None:
    await record.write([*(("signal", "", "up", ago) for ago in range(3003, -1, -5)),
                        *(("telegram", "", "up", ago) for ago in range(3000, 2900, -5))])
    await prune_sources(record.engine, {"source_health": 1}, None,
                        now=datetime.fromtimestamp(NOW / 1000, UTC))
    assert await _stretches(record) == [
        ("signal", "", "up", NOW - 1438 * MINUTE, NOW - 3 * MINUTE)]
    async with record.engine.connect() as conn:
        first = await conn.scalar(sa.select(sa.func.min(SOURCE_HEALTH.c.at_ms)))
    assert first == NOW - 1438 * MINUTE


_MIGRATION = importlib.import_module(
    "nora.infra.sql.migrations.versions.0224_source_health_stretch")


async def test_folding_all_readings_tells_what_each_one_told(record: Record) -> None:
    await record.write(_a_random_record(random.Random(3), 2))
    kept = await _stretches(record)
    async with record.engine.begin() as conn:
        await conn.execute(sa.text("SELECT nora_source_health_fold()"))
    assert len(kept) > 20
    assert await _stretches(record) == kept


async def test_the_upgrade_stops_no_writer_while_it_folds_and_loses_nothing(
    empty_pg_url: str,
) -> None:
    """Readings that another process writes once the long fold is over: one of now and one dated
    back. They can be written then, so no lock is held, and the upgrade tells them."""
    config, engine = alembic_config(empty_pg_url), create_sql_engine(empty_pg_url)
    seen: list[str] = []
    insert = ("INSERT INTO source_health (source, scope, event, outcome, at_ms) "
              "VALUES ('signal', '', 'poll', %s, %s)")
    with psycopg.connect(make_url(empty_pg_url).set(drivername="postgresql").render_as_string(
            hide_password=False), autocommit=True) as other:

        def beside(_c: Any, _cur: Any, statement: str, *_: Any) -> None:
            if "nora_source_health_fold()" in statement and "CREATE" not in statement:
                seen.append(statement)
                other.execute("SET lock_timeout = '2s'")
                other.execute(insert, ("up", NOW))
                other.execute(insert, ("down", NOW - 90_000))

        try:
            await asyncio.to_thread(command.upgrade, config, _MIGRATION.down_revision)
            for ago in range(60, 0, -1):
                other.execute(insert, ("up", NOW - ago * MINUTE))
            sa.event.listen(sa.Engine, "after_cursor_execute", beside)
            try:
                await asyncio.to_thread(command.upgrade, config, _MIGRATION.revision)
            finally:
                sa.event.remove(sa.Engine, "after_cursor_execute", beside)
            told = [(outcome, (NOW - begin) / MINUTE, (NOW - end) / MINUTE)
                    for *_, outcome, begin, end in await _stretches(Record(engine, None))]
        finally:
            await engine.dispose()
    assert len(seen) == 1
    assert told == [("up", 60, 2), ("down", 1.5, 1.5), ("up", 1, 0)]


async def test_two_writers_of_one_source_make_no_stretch_over_the_others(record: Record) -> None:
    await record.bridge(("up", 30, 21))
    s = sa.insert(SOURCE_HEALTH)
    row = {"source": "signal", "scope": "", "event": "poll", "detail": ""}
    async with record.engine.connect() as first, record.engine.connect() as second:
        await first.execute(s, {**row, "outcome": "down", "at_ms": NOW - 20 * MINUTE})
        later = asyncio.create_task(second.execute(
            s, {**row, "outcome": "up", "at_ms": NOW - 19 * MINUTE}))
        await asyncio.sleep(0.3)
        assert not later.done(), "it waits for the first one"
        await first.commit()
        await later
        await second.commit()
    assert [(outcome, (NOW - begin) // MINUTE, (NOW - end) // MINUTE)
            for *_, outcome, begin, end in await _stretches(record)] == [
        ("up", 30, 21), ("down", 20, 20), ("up", 19, 19)]


async def test_a_copy_of_readings_is_told_once_at_its_end(record: Record) -> None:
    """As a restore does it: told one by one, a million readings would take hours."""
    async with record.engine.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        await conn.execute(sa.insert(SOURCE_HEALTH), [
            {"source": "signal", "scope": "", "event": "poll", "outcome": "up", "detail": "",
             "at_ms": NOW - ago * MINUTE} for ago in (2, 1, 0)])
        assert await conn.scalar(sa.select(sa.func.count()).select_from(
            SOURCE_HEALTH_STRETCH)) == 0
        await _rebuild_derived(conn)
    assert await _stretches(record) == [("signal", "", "up", NOW - 2 * MINUTE, NOW)]


def test_no_part_tells_of_a_silence_that_a_stretch_hides() -> None:
    assert status_api._SHORTEST_SILENCE_MS >= _MIGRATION._GAP_MS
