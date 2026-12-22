"""The recognition notice against real Postgres, in both identity modes: who is told, when, and
by which message; that an unconfirmed send tells nobody and an uncertain one is never repeated."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from nora.app.api import recognition
from nora.domain.recognition import NoticeAttempt
from nora.infra.sql.engine import create_sql_engine
from nora.policy import Policy
from tests.infra.recognition_notice_world import (
    ADA,
    ADA_FORMER,
    AWAY,
    BEN,
    CLEO,
    DAY,
    ELSEWHERE,
    HOME,
    MUTE,
    QUIET,
    SIDE,
    TEXT,
    UNIT,
    World,
)

MINUTE = timedelta(minutes=1)


@pytest.fixture(params=["file", "managed"])
async def world(
    request: pytest.FixtureRequest, clean_pg_url: str, tmp_path: Path,
) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    world = World(engine, tmp_path)
    if request.param == "file":
        world.use_files(tmp_path)
    else:
        await world.use_managed()
    world.restart()
    try:
        yield world
    finally:
        await engine.dispose()


async def test_a_room_is_told_once_when_recognition_starts_there(world: World) -> None:
    sent_at = await world.noticed()

    assert [(t.conversation_id, t.conversation_type, text)
            for t, text in world.adapter.sent] == [(HOME, "group", TEXT)]
    told = await world.told(ADA, BEN)
    assert set(told[ADA]) == set(told[BEN]) == {UNIT}
    assert abs(told[ADA][UNIT] - sent_at) < timedelta(seconds=1)
    (attempt,), (line,) = await world.attempts(), await world.nora_lines()
    assert (attempt.state, attempt.message_id, line.body) == ("told", line.id, TEXT)

    for _ in range(4):
        await world.tick(DAY)
    assert world.rooms_sent() == [HOME]


async def test_a_room_where_nora_may_not_speak_unprompted_gets_no_notice(world: World) -> None:
    world.policy = Policy(tuple(replace(room, proactive=False) for room in world.policy.rooms()))
    world.restart()

    await world.noticed()

    assert world.rooms_sent() == []
    assert await world.told_in() == set()


async def test_a_newcomer_gets_a_notice_at_most_a_day_after_the_last(world: World) -> None:
    first = await world.noticed()
    world.put(HOME, ADA, BEN, CLEO)

    for _ in range(3):
        await world.tick(QUIET)
    assert world.rooms_sent() == [HOME] and await world.told_in() == {ADA, BEN}

    world.clock.now = first + DAY + MINUTE
    second = await world.noticed()
    assert world.rooms_sent() == [HOME, HOME]
    told = await world.told(ADA, CLEO)
    assert abs(told[ADA][UNIT] - first) < timedelta(seconds=1)
    assert abs(told[CLEO][UNIT] - second) < timedelta(seconds=1)
    assert (await world.attempts())[1].viewers == [CLEO]


async def test_two_newcomers_within_the_quiet_time_share_one_notice(world: World) -> None:
    world.put(HOME, ADA)
    await world.tick()
    world.put(HOME, ADA, BEN)
    await world.tick(QUIET - MINUTE)

    await world.tick(2 * MINUTE)
    assert world.rooms_sent() == []

    await world.tick(QUIET)
    assert world.rooms_sent() == [HOME] and await world.told_in() == {ADA, BEN}


async def test_a_person_told_in_another_room_of_the_unit_causes_no_notice(world: World) -> None:
    world.put(SIDE, ADA, BEN)
    world.put(AWAY, ADA)

    await world.noticed()

    assert sorted(world.rooms_sent()) == [AWAY, HOME]
    assert await world.told_in(ELSEWHERE) == {ADA}

    world.put(SIDE, ADA, BEN, CLEO)
    await world.noticed()
    assert sorted(world.rooms_sent()) == [AWAY, HOME, SIDE]
    assert await world.told_in() == {ADA, BEN, CLEO}


async def test_a_refused_send_tells_nobody_and_waits_a_day(world: World) -> None:
    world.adapter.fate = "rejected"
    await world.noticed()
    world.adapter.fate = "confirmed"

    assert await world.told_in() == set()
    assert [a.state for a in await world.attempts()] == ["not_sent"]
    await world.noticed()
    assert world.rooms_sent() == [HOME]

    world.clock.pass_time(DAY)
    await world.noticed()
    assert world.rooms_sent() == [HOME, HOME] and await world.told_in() == {ADA, BEN}


async def test_an_uncertain_send_is_never_repeated_and_tells_once_the_ledger_confirms(
    world: World,
) -> None:
    world.adapter.fate = "lost"
    world.put(SIDE, ADA, BEN)
    await world.noticed()
    world.adapter.fate = "confirmed"

    for _ in range(3):
        await world.tick(DAY)
    assert world.rooms_sent() == [HOME] and await world.told_in() == set()

    await world.adapter.ledger("confirmed")
    await world.tick()
    assert world.rooms_sent() == [HOME] and await world.told_in() == {ADA, BEN}


async def test_a_newcomers_notice_also_tells_those_left_uncertain(world: World) -> None:
    world.adapter.fate = "lost"
    await world.noticed()
    world.adapter.fate = "confirmed"
    world.put(HOME, ADA, BEN, CLEO)

    world.clock.pass_time(DAY)
    await world.noticed()

    assert world.rooms_sent() == [HOME, HOME]
    assert await world.told_in() == {ADA, BEN, CLEO}


async def test_a_send_that_never_reached_the_bridge_is_sent_a_day_later(world: World) -> None:
    world.adapter.fate = "unreached"
    await world.noticed()
    assert [a.state for a in await world.attempts()] == ["open"]
    world.adapter.fate = "confirmed"

    world.clock.pass_time(DAY)
    await world.noticed()

    assert [a.state for a in await world.attempts()] == ["not_sent", "told"]
    assert await world.told_in() == {ADA, BEN}


async def test_only_the_people_read_before_the_send_are_told(world: World) -> None:
    """Ben leaves and Cleo joins while it is being sent: Ben could view it, Cleo could not."""
    world.adapter.while_sending = lambda: world.put(HOME, ADA, CLEO)
    sent_at = await world.noticed()
    world.adapter.while_sending = None

    assert await world.told_in() == {ADA, BEN}

    world.clock.pass_time(DAY)
    await world.noticed()
    assert await world.told_in() == {ADA, BEN, CLEO}
    assert (await world.told(CLEO))[CLEO][UNIT] > sent_at + DAY


async def test_a_room_whose_members_cannot_be_read_is_sent_nothing(world: World) -> None:
    await world.tick()
    world.rosters.fail = True
    await world.tick(QUIET)

    assert world.rooms_sent() == [] and await world.attempts() == []

    world.rosters.fail = False
    await world.tick()
    assert world.rooms_sent() == [HOME]


async def test_a_platform_that_is_not_live_is_sent_nothing(world: World) -> None:
    world.live = False
    await world.noticed()
    assert world.rooms_sent() == [] and await world.attempts() == []

    world.live = True
    await world.noticed()
    assert world.rooms_sent() == [HOME]


async def test_a_person_told_under_a_former_id_is_told(world: World) -> None:
    world.put(HOME, ADA)
    attempt = NoticeAttempt(uuid4(), UNIT, "signal", SIDE, (ADA_FORMER,), world.clock())
    await world.notices.begin_attempt(attempt)
    async with world.engine.begin() as conn:
        await world.notices.link_line(conn, attempt, 1)
    await world.notices.settle(attempt.id, told_at=world.clock())

    await world.noticed()
    assert world.rooms_sent() == []
    assert set(await world.notices.told((ADA, ADA_FORMER))) == {UNIT}

    world.put(HOME, ADA, BEN)
    await world.noticed()
    assert world.rooms_sent() == [HOME]


async def test_a_restart_in_the_middle_of_a_send_settles_it_and_sends_no_second(
    world: World,
) -> None:
    world.adapter.fate = "died"
    await world.tick()
    with pytest.raises(asyncio.CancelledError):
        await world.tick(QUIET)
    assert [a.state for a in await world.attempts()] == ["open"]

    world.adapter.fate = "confirmed"
    world.restart()
    for _ in range(3):
        await world.tick(DAY)
    assert world.rooms_sent() == [HOME] and await world.told_in() == set()

    await world.adapter.ledger("confirmed")
    await world.tick()
    assert world.rooms_sent() == [HOME] and await world.told_in() == {ADA, BEN}


async def test_unreadable_grants_and_a_room_nobody_may_speak_in_send_nothing(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    world = World(engine, tmp_path)
    try:
        await world.use_managed()
        world.restart()
        world.rosters.groups = {}
        world.put(MUTE, ADA, BEN)
        await world.noticed()
        assert world.rooms_sent() == []

        world.put(HOME, ADA, BEN)
        world.grants.down = True
        await world.noticed()
        assert world.rooms_sent() == [] and await world.attempts() == []

        world.grants.down = False
        await world.noticed()
        assert world.rooms_sent() == [HOME]
    finally:
        await engine.dispose()


async def test_the_holders_own_state_follows_the_record(world: World) -> None:
    """The wired choice reads this record: not started before the notice, on after it."""
    own = recognition(engine=world.engine, bindings=world.access)  # type: ignore[arg-type]
    before = await own.own(ADA)
    await world.noticed()
    after = await own.own(ADA)

    assert before is not None and before.state == "not_started"
    assert after is not None and after.state == "on"
