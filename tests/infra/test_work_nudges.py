"""What the store writes that record or put back work say once they have committed, and what they
say when they have not. Real Postgres, because the promise is about its commits."""



import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
import sqlalchemy as sa

from nora.domain.work_nudges import WorkKind
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.compute_jobs import SqlComputeJobStore
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.migrations_runner import sync_url_for
from nora.infra.sql.otp import SqlOtpStore
from nora.infra.sql.work_nudges import nudge_after_commit, send_after_commit
from nora.memory.adapters.graph_clock import SqlDueSchedules
from tests.infra.test_cognitive_graph_admission import PASS
from tests.infra.test_cognitive_graph_admission import engine as engine
from tests.infra.test_compute_job_ownership import _job
from tests.infra.test_delivery_arbitration import _commit, _scheduled, _tool
from tests.infra.test_graph_commit import _open
from tests.infra.test_retrieval_scope import AT, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_claims import GROUP, POLICY, claim_store, stimulus

ROOM_KEY = "signal:room-1"
CHALLENGE = uuid.UUID(int=7)
NOON = datetime(2098, 1, 1, 12, 0, tzinfo=UTC)


class _Sent:
    """Keeps what was sent; with a `probe`, also what another connection saw at that moment."""

    def __init__(self, probe: Any = None) -> None:
        self.sent: list[tuple[WorkKind, str, datetime | None]] = []
        self.seen: list[Any] = []
        self._probe = probe

    def send(self, kind, key, at=None):
        self.sent.append((kind, key, at))
        if self._probe is not None:
            self.seen.append(self._probe())


class _Broken(_Sent):
    def send(self, kind, key, at=None):
        super().send(kind, key, at)
        raise ConnectionError("no way out")


@dataclass
class _Desk:
    engine: Any
    scenario: Any
    nudges: _Sent
    facts: dict[str, Any] = field(default_factory=dict)

    def forget(self) -> None:
        """What came before the write under test does not count."""
        self.nudges.sent.clear()

    @property
    def bridge(self) -> SqlBridgeStore:
        return SqlBridgeStore(self.engine)


async def _enqueue(conn, store, kind="turn"):
    await store.enqueue_work(conn, event_id=None, kind=kind, ordinal=1, platform="signal",
                             account_key="a", conversation_id="room-1", payload={})


async def _claimed(desk):
    async with desk.engine.begin() as conn:
        await _enqueue(conn, desk.bridge)
    work = await desk.bridge.claim_next(owner="one")
    desk.forget()
    return work


async def _records_room_work(desk):
    async with desk.engine.begin() as conn:
        await _enqueue(conn, desk.bridge)
    return (await desk.bridge.nonterminal_work())[0].kind


async def _parks_room_work(desk):
    work = await _claimed(desk)
    await desk.bridge.repark_work(work.id, generation=work.generation, seconds=90)
    async with desk.engine.connect() as conn:
        desk.facts["due"] = await conn.scalar(sa.text("SELECT due_at FROM bridge_work"))
    return (await desk.bridge.nonterminal_work())[0].generation


async def _ends_an_attempt(desk):
    work = await _claimed(desk)
    async with desk.engine.begin() as conn:
        return await desk.bridge.finish_work(
            conn, work.id, generation=work.generation, state="retryable_failure")


async def _fails_an_attempt(desk):
    work = await _claimed(desk)
    async with desk.engine.begin() as conn:
        ended = await desk.bridge.finish_work(
            conn, work.id, generation=work.generation, state="retryable_failure", again_in=90)
        desk.facts["due"] = await conn.scalar(sa.text(
            "SELECT due_at FROM bridge_work WHERE due_at > now() + interval '1 minute'"))
        return ended


async def _frees_a_dead_owners_work(desk):
    await _claimed(desk)
    async with desk.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE bridge_work SET leased_until = now() - interval '1 second'"))
    return await desk.bridge.expire_leases()


async def _records_a_change(desk):
    await stimulus(desk.scenario, "generated-change")
    return len(await SqlGraphStimuli(desk.scenario.engine).read(UNIT))


async def _makes_an_intention_due(desk):
    await stimulus(desk.scenario, "generated-due", kind="intention_due", age=0)
    return len(await SqlGraphStimuli(desk.scenario.engine).read(UNIT))


async def _finds_a_unit_not_ready(desk):
    await stimulus(desk.scenario, "generated-change", age=0)
    desk.forget()
    return await claim_store(desk.scenario).claim(GROUP, AT, POLICY)


async def _records_a_schedule(desk):
    [entry] = await _commit(_tool(desk.engine), _scheduled())
    return entry["status"]


async def _records_a_review_time(desk):
    [entry] = await _commit(_tool(desk.engine), _open(review_time="2098-05-01T10:00:30Z"))
    return entry["status"]


async def _publishes_one_of_a_series(desk):
    await intention(desk.scenario, "generated-series", delivery_mode="choose_moment", trigger={
        "kind": "time", "at": AT.isoformat(), "zone": "UTC",
        "recurrence": {"every": "daily", "count": 3}})
    desk.forget()
    await SqlDueSchedules(desk.scenario.engine).publish_due(int(AT.timestamp() // 60))
    return len(await SqlGraphStimuli(desk.scenario.engine).read(UNIT))


async def _asks_for_a_code(desk):
    return await SqlOtpStore(desk.engine).issue(
        challenge_id=CHALLENGE, person_id="generated-person", purpose="sign_in",
        platform="signal", issued_at=AT, expires_at=AT + timedelta(minutes=5))


async def _records_a_job(desk):
    await SqlComputeJobStore(desk.engine).create(_job(backend_job_id="handle-1"))
    return len(await SqlComputeJobStore(desk.engine).pending(limit=5))


#: Each place, what it answers its caller, and the nudge it owes.
PLACES = {
    "room work recorded": (_records_room_work, "turn", (WorkKind.ROOM, ROOM_KEY, None)),
    "room work parked": (_parks_room_work, 2, (WorkKind.ROOM, ROOM_KEY, "due")),
    "attempt ended": (_ends_an_attempt, True, (WorkKind.ROOM, ROOM_KEY, None)),
    "attempt failed": (_fails_an_attempt, True, (WorkKind.ROOM, ROOM_KEY, "due")),
    "dead owner's work freed": (_frees_a_dead_owners_work, 1, (WorkKind.ROOM, ROOM_KEY, None)),
    "change recorded": (
        _records_a_change, 1, (WorkKind.REFLECTION, UNIT, AT - timedelta(seconds=5))),
    "intention made due": (_makes_an_intention_due, 1, (WorkKind.REMINDER, UNIT, AT)),
    "unit not ready yet": (_finds_a_unit_not_ready, None, (
        WorkKind.REFLECTION, UNIT, AT + timedelta(seconds=1, microseconds=1))),
    "schedule recorded": (_records_a_schedule, "admitted", (WorkKind.DUE_TIME, PASS.unit, NOON)),
    "review time recorded": (_records_a_review_time, "admitted", (
        WorkKind.DUE_TIME, PASS.unit, datetime(2098, 5, 1, 10, 1, tzinfo=UTC))),
    "series moved on": (
        _publishes_one_of_a_series, 1, (WorkKind.DUE_TIME, UNIT, AT + timedelta(days=1))),
    "code asked for": (_asks_for_a_code, True, (WorkKind.SIGN_IN_CODE, str(CHALLENGE), None)),
    "job recorded": (_records_a_job, 1, (WorkKind.JOB_RESULT, "handle-1", None)),
}


def _desk(engine, scenario, nudges) -> _Desk:
    for one in (engine, scenario.engine):
        send_after_commit(one, nudges)
    return _Desk(engine, scenario, nudges)


@pytest.mark.parametrize("place", PLACES)
async def test_every_place_that_records_or_puts_back_work_sends_its_nudge(engine, scenario, place):
    act, answer, (kind, key, at) = PLACES[place]
    desk = _desk(engine, scenario, _Sent())
    assert await act(desk) == answer
    assert (kind, key, desk.facts["due"] if at == "due" else at) in desk.nudges.sent


@pytest.mark.parametrize("place", PLACES)
async def test_a_nudge_that_fails_leaves_the_work_and_the_answer_as_they_were(
    engine, scenario, place, caplog,
):
    caplog.set_level(logging.WARNING, logger="nora.domain.work_nudges")
    act, answer, _ = PLACES[place]
    desk = _desk(engine, scenario, _Broken())
    assert await act(desk) == answer
    assert "nudge not sent (ConnectionError)" in caplog.text


async def test_another_connection_sees_the_work_when_its_nudge_is_sent(engine, clean_pg_url):
    def seen_elsewhere():
        with psycopg.connect(sync_url_for(clean_pg_url).replace("+psycopg", "")) as other:
            return other.execute("SELECT count(*) FROM bridge_work").fetchone()[0]

    nudges = _Sent(seen_elsewhere)
    send_after_commit(engine, nudges)
    async with engine.begin() as conn:
        await _enqueue(conn, SqlBridgeStore(engine))
        assert seen_elsewhere() == 0
    assert nudges.seen == [1]


async def test_nothing_is_sent_for_a_transaction_that_rolls_back(engine):
    nudges = _Sent()
    send_after_commit(engine, nudges)
    with pytest.raises(RuntimeError, match="after the write"):
        async with engine.begin() as conn:
            await _enqueue(conn, SqlBridgeStore(engine))
            raise RuntimeError("after the write")
    async with engine.begin() as conn:  # the same pooled connection, with nothing left on it
        await conn.execute(sa.text("SELECT 1"))
    assert nudges.sent == []
    async with engine.begin() as conn:  # positive control
        await _enqueue(conn, SqlBridgeStore(engine))
    assert len(nudges.sent) == 1


async def test_a_rollback_and_a_commit_on_one_connection_send_only_what_was_committed(engine):
    nudges = _Sent()
    send_after_commit(engine, nudges)
    async with engine.connect() as conn:
        await _enqueue(conn, SqlBridgeStore(engine))
        await conn.rollback()
        await conn.execute(sa.text("SELECT 1"))
        nudge_after_commit(conn, WorkKind.REMINDER, "home")
        await conn.commit()
    assert (WorkKind.REMINDER, "home", None) in nudges.sent
    assert WorkKind.ROOM not in {kind for kind, _, _ in nudges.sent}


async def test_work_cancelled_in_the_middle_of_a_query_still_ends_as_cancelled(engine):
    send_after_commit(engine, _Sent())
    asking = asyncio.Event()

    async def works():
        async with engine.begin() as conn:
            await _enqueue(conn, SqlBridgeStore(engine))
            asking.set()
            await conn.execute(sa.text("SELECT pg_sleep(30)"))

    task = asyncio.create_task(works())
    await asking.wait()
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_writer_inside_a_larger_transaction_sends_only_when_that_commits(engine):
    nudges = _Sent()
    send_after_commit(engine, nudges)
    async with engine.begin() as conn:
        async with conn.begin_nested():
            await _enqueue(conn, SqlBridgeStore(engine))
        await conn.execute(sa.text("SELECT 1"))
        assert nudges.sent == []
    assert nudges.sent == [(WorkKind.ROOM, ROOM_KEY, None)]


async def test_a_process_that_sends_no_nudges_records_as_before(engine):
    async with engine.begin() as conn:
        await _enqueue(conn, SqlBridgeStore(engine))
        nudge_after_commit(conn, WorkKind.ROOM, ROOM_KEY)
        assert not any("nudge" in str(key) for key in conn.sync_connection.info)
    assert len(await SqlBridgeStore(engine).nonterminal_work()) == 1


async def test_a_stimulus_recorded_twice_sends_one_nudge(engine, scenario):
    desk = _desk(engine, scenario, _Sent())
    await stimulus(scenario, "generated-change")
    [recorded] = await SqlGraphStimuli(scenario.engine).read(UNIT)
    assert len(desk.nudges.sent) == 1
    await SqlGraphStimuli(scenario.engine).append(recorded)
    assert len(desk.nudges.sent) == 1
