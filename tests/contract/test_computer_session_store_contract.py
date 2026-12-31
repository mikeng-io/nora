"""One suite, both implementations of `ComputerSessionStore` (migration
`0082_computer_sessions`): the Postgres store on a database migrated once per module
and truncated between tests, and the in-memory fake.

What both must hold: a call in a room with no open session opens exactly
one, and a call while one is open continues it (even two at once); expiry
is a compare-and-set on `last_activity_at`, so a call that lands between the
sweeper's read and its write keeps the session open; an expired session is
never continued, the next call opens a new one; nothing is deleted.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.domain.computer_sessions import ComputerSessionStore
from nora.domain.computer_tasks import ComputerTask
from nora.infra.sql.computer_sessions import SqlComputerSessionStore
from nora.infra.sql.computer_tasks import SqlComputerTaskStore
from nora.infra.sql.engine import create_sql_engine
from nora.testing import FakeComputerSessionStore, FakeComputerTaskStore

T0 = datetime(2026, 9, 30, 12, 0, tzinfo=UTC)
SCOPE = "ab" * 16
OTHER = "cd" * 16


@pytest.fixture(scope="module")
def _sessions_db(pg_module_url: str) -> str:
    return pg_module_url


@pytest.fixture(params=["fake", "sql"])
async def store(request: Any) -> AsyncIterator[Any]:
    if request.param == "fake":
        yield FakeComputerSessionStore(tasks=FakeComputerTaskStore())
        return
    engine = create_sql_engine(request.getfixturevalue("_sessions_db"))
    try:
        yield SqlComputerSessionStore(engine)
    finally:
        async with engine.begin() as conn:
            # The row-history guard refuses a TRUNCATE unless switched off.
            await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
            await conn.execute(sa.text("TRUNCATE computer_sessions, computer_tasks"))
        await engine.dispose()


@pytest.fixture
def tasks_of():
    return lambda store: (store._tasks if isinstance(store, FakeComputerSessionStore)
                          else SqlComputerTaskStore(store._engine))


async def _open(store, *, scope=SCOPE, conversation_id="conv-1", now=T0, objective="fit it"):
    return await store.continue_or_open(
        platform="signal", conversation_id=conversation_id, scope=scope,
        objective=objective, actor="tag", tag_id="tag-1", now=now,
    )


def test_both_satisfy_the_port():
    assert isinstance(FakeComputerSessionStore(), ComputerSessionStore)
    assert isinstance(SqlComputerSessionStore(engine=None), ComputerSessionStore)  # type: ignore[arg-type]


async def test_a_call_in_a_room_with_no_open_session_opens_exactly_one(store):
    session, opened = await _open(store)
    assert opened is True
    assert (session.status, session.objective, session.scope) == ("open", "fit it", SCOPE)
    assert session.created_at == session.last_activity_at == T0
    assert session.created_by_tag == "tag-1" and session.actor == "tag"
    rooms = await store.for_scope(scopes=(SCOPE,), rooms={"signal:conv-1"}, limit=10)
    assert [s.id for s in rooms] == [session.id]


async def test_a_call_while_a_session_is_open_continues_it_not_a_second(store):
    first, _ = await _open(store)
    later = T0 + timedelta(minutes=5)
    again, opened = await _open(store, now=later, objective="a different message")
    assert opened is False
    assert again.id == first.id
    assert again.objective == "fit it"  # the objective is the opener's
    assert again.last_activity_at == later and again.updated_at == later
    assert len(await store.open_sessions(limit=10)) == 1


async def test_two_concurrent_first_calls_share_one_session(store):
    results = await asyncio.gather(*(_open(store) for _ in range(5)))
    assert len({s.id for s, _ in results}) == 1
    assert sum(opened for _, opened in results) == 1


async def test_rooms_have_their_own_sessions(store):
    mine, _ = await _open(store)
    theirs, opened = await _open(store, scope=OTHER, conversation_id="conv-2")
    assert opened is True and theirs.id != mine.id


async def test_expire_is_a_compare_and_set_on_last_activity(store):
    session, _ = await _open(store)
    # A call lands between the sweeper's read and its write.
    await _open(store, now=T0 + timedelta(seconds=1))
    missed = await store.expire(session.id, seen_last_activity_at=T0, reason="idle",
                                now=T0 + timedelta(hours=25))
    assert missed is None
    [still] = await store.open_sessions(limit=10)
    assert still.status == "open"
    expired = await store.expire(session.id, seen_last_activity_at=still.last_activity_at,
                                 reason="idle", now=T0 + timedelta(hours=26))
    assert expired is not None
    assert (expired.status, expired.expired_reason) == ("expired", "idle")
    assert expired.expired_at == T0 + timedelta(hours=26)
    # A second sweep finds nothing to expire.
    assert await store.expire(session.id, seen_last_activity_at=still.last_activity_at,
                              reason="idle", now=T0 + timedelta(hours=27)) is None


async def test_the_next_call_after_an_expiry_opens_a_new_session_and_keeps_the_old(store):
    session, _ = await _open(store)
    await store.expire(session.id, seen_last_activity_at=T0, reason="idle",
                       now=T0 + timedelta(hours=25))
    fresh, opened = await _open(store, now=T0 + timedelta(hours=30), objective="next task")
    assert opened is True and fresh.id != session.id
    rooms = await store.for_scope(scopes=(SCOPE,), rooms={"signal:conv-1"}, limit=10)
    assert [(s.id, s.status) for s in rooms] == [(fresh.id, "open"), (session.id, "expired")]
    assert await store.open_sessions(limit=10) == [fresh]


async def test_open_sessions_lists_the_longest_idle_first(store):
    a, _ = await _open(store, now=T0 + timedelta(hours=2))
    b, _ = await _open(store, scope=OTHER, conversation_id="conv-2", now=T0)
    assert [s.id for s in await store.open_sessions(limit=10)] == [b.id, a.id]


async def test_resources_are_noted_without_moving_activity(store):
    session, _ = await _open(store)
    later = T0 + timedelta(hours=1)
    await store.note_resources(session.id, tmux=["scrape", "scrape", "fit"], now=later)
    await store.note_resources(session.id, tmux=["fit", "plot"], now=later)
    [got] = await store.open_sessions(limit=10)
    assert got.held_tmux == ("scrape", "fit", "plot")
    assert got.last_activity_at == T0
    await store.expire(session.id, seen_last_activity_at=T0, reason="jobs_ended",
                       now=later)
    await store.note_resources(session.id, tmux=["late"], now=later)
    [expired] = await store.for_scope(scopes=(SCOPE,), rooms={"signal:conv-1"}, limit=10)
    assert expired.held_tmux == ("scrape", "fit", "plot")


async def test_a_naive_datetime_is_refused(store):
    with pytest.raises(ValueError):
        await _open(store, now=datetime(2026, 9, 30, 12, 0))


async def test_a_background_caller_only_continues_never_opens(store):
    none = await store.continue_or_open(
        platform="signal", conversation_id="conv-1", scope=SCOPE, objective="",
        actor="dreamer:proactive", tag_id="", now=T0, open_new=False)
    assert none is None and await store.open_sessions(limit=10) == []
    opened, _ = await _open(store)
    later = T0 + timedelta(minutes=1)
    got = await store.continue_or_open(
        platform="signal", conversation_id="conv-1", scope=SCOPE, objective="",
        actor="dreamer:proactive", tag_id="", now=later, open_new=False)
    assert got is not None and got[0].id == opened.id and got[1] is False
    assert got[0].last_activity_at == later


async def test_two_rooms_of_one_computer_each_have_an_open_session_of_their_own(store):
    games, _ = await _open(store, conversation_id="games", objective="scores")
    friends, opened = await _open(store, conversation_id="friends", now=T0 + timedelta(minutes=1))
    assert opened and friends.id != games.id
    same_id_elsewhere, opened = await store.continue_or_open(
        platform="discord", conversation_id="games", scope=SCOPE, objective="", actor="tag",
        tag_id="", now=T0 + timedelta(minutes=2))
    assert opened and same_id_elsewhere.id != games.id
    again, opened = await _open(store, conversation_id="games", now=T0 + timedelta(minutes=3))
    assert not opened and again.id == games.id
    assert {s.id for s in await store.open_sessions(limit=10)} == {
        games.id, friends.id, same_id_elsewhere.id}, "the sweep sees every room's"


async def test_a_computer_knows_whether_another_room_ever_used_it(store, tasks_of):
    async def beside(*rooms, scope=SCOPE):
        return await store.used_beside(scope=scope, rooms=set(rooms))

    assert not await beside("signal:games")
    await _open(store, conversation_id="games")
    assert not await beside("signal:games") and await beside("signal:friends")
    assert not await beside("signal:friends", scope=OTHER)
    tasks = tasks_of(store)

    async def queued(kind="worker", **origin):
        await tasks.enqueue(ComputerTask(
            id=uuid4(), scope=SCOPE, kind=kind, status="done", payload={}, origin=origin,
            created_at=T0, updated_at=T0))

    # The sweep's own row is nobody's work. A worker opens no session: its queued row tells.
    await queued("maintenance")
    assert not await beside("signal:games")
    await queued(platform="signal", conversation_id="friends", actor="subagent")
    assert await beside("signal:games")
    assert not await beside("signal:games", "signal:friends")
    # A pass over the unit is bound to one room and is from all that it names.
    unit_pass = {"platform": "signal", "conversation_id": "games", "actor": "dreamer:cognition"}
    await queued("native", **unit_pass, rooms=["signal:games", "signal:left"])
    assert await beside("signal:games", "signal:friends")
    assert not await beside("signal:games", "signal:friends", "signal:left")
    await queued("native", **unit_pass)
    assert await beside("signal:games", "signal:friends", "signal:left"), "it cannot say"


async def test_sessions_of_other_rooms_never_push_out_an_open_one(store):
    mine, _ = await _open(store, conversation_id="games")
    for minute in range(1, 5):
        await _open(store, conversation_id=f"other-{minute}", now=T0 + timedelta(minutes=minute))
    async def found(*rooms, scope=SCOPE):
        return [s.id for s in await store.for_scope(scopes=(scope,), rooms=set(rooms), limit=2)]

    assert await found("signal:games") == [mine.id]
    assert await found("discord:games") == await found() == []
    assert await found("signal:games", scope=OTHER) == []
    assert len(await found("signal:games", "signal:other-1", "signal:other-2")) == 2
