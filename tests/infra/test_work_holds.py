"""Two Nora processes on one Postgres share each unit's reflection, each operation identity and each
rented computer.

Each `WakePoller`, door or computer over its own engine stands for one process. A hold running out
is time passing on Postgres's clock: `_age` moves its expiry into the past instead of sleeping for
it.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.app.wake_pass import wake_lane
from nora.app.wake_poller import WakePoller
from nora.config import CognitionConfig
from nora.domain.computer import SandboxStatus, computer_unit_scope
from nora.domain.graph_stimuli import GraphStimulus
from nora.engagement import slots
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.memory import WakeClaim, WakeClosed, WakeFailed, WakeGroup
from nora.obs.metrics import Metrics
from nora.web.v1 import build_door
from nora.web.v1.operations import IdentityLocks, _UnansweredError
from tests.unit.bedrock_wire import made_up_sign_in
from tests.unit.code_interpreter_wire import CodeInterpreterWire
from tests.web.test_operations_several_owners_v1 import _CALLERS, PATH, owners, submit

UNIT = "home"
LANE = wake_lane(UNIT)
NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)


async def _sql(url: str, statement: str, **params: Any) -> list:
    engine = create_sql_engine(url)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(sa.text(statement), params)
            return list(result.all()) if result.returns_rows else []
    finally:
        await engine.dispose()


async def _rows(url: str) -> list:
    return await _sql(url, "SELECT work, holder FROM work_hold")


async def _age(url: str) -> None:
    await _sql(url, "UPDATE work_hold SET held_until = now() - interval '1 second'")


async def _until(check, *, seconds: float = 10.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not await check():
        assert loop.time() < deadline, "condition not reached in time"
        await asyncio.sleep(0.01)


class _Counted(SqlRoomHolds):
    """The shared store, counting its statements; once `broken`, each fails as a dropped one's."""

    broken = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.statements = 0

    def _check(self) -> None:
        self.statements += 1
        if self.broken:
            raise sa.exc.OperationalError("SELECT 1", {}, ConnectionResetError("gone"))

    async def take(self, room, holder, *, replaces=None):
        self._check()
        return await super().take(room, holder, replaces=replaces)

    async def renew(self, room, holder):
        self._check()
        return await super().renew(room, holder)

    async def release(self, room, holder):
        self._check()
        return await super().release(room, holder)


@pytest.fixture
async def engines(clean_pg_url):
    """A factory of process engines, disposed after the test."""
    made = []

    def engine():
        made.append(create_sql_engine(clean_pg_url))
        return made[-1]

    yield engine
    for engine_ in made:
        await engine_.dispose()


class _Claims:
    """The claim store's answers: one due group in `UNIT`, a fresh claim each time it is asked."""

    def __init__(self, *, due: bool = True) -> None:
        self.due = due
        self.claimed = 0
        self.settled: list = []

    async def groups(self, now, policy):
        return ((WakeGroup(UNIT, None),) if self.due else ()), 0

    async def recover(self, now, bound, running=frozenset(), unit=None):
        return None

    async def claim(self, group, now, policy):
        self.claimed += 1
        stimulus = GraphStimulus(UNIT, "new_item", f"item-{uuid4().hex}", now, "messages")
        return WakeClaim(group, (stimulus,), now, "settled")

    async def settle(self, claim, outcome, now):
        self.settled.append(outcome)
        return 0


class _Reflection:
    """A wake pass that writes a step every 10 ms until `done` is set."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.done = asyncio.Event()
        self.writes = 0

    async def run(self, claim):
        self.started.set()
        while not self.done.is_set():
            self.writes += 1
            await asyncio.sleep(0.01)
        return WakeClosed()


def _process(engine, *, claims=None, kind=SqlRoomHolds):
    reflection, metrics = _Reflection(), Metrics()
    holds = kind(engine, seconds=60.0, work=True)
    poller = WakePoller(claims or _Claims(), reflection, metrics, lambda: NOW,
                        config=CognitionConfig(), holds=holds)
    return poller, reflection, metrics, holds


def _single_flight(metrics: Metrics) -> int:
    return metrics.get("nora_cognition_wake_brakes_total", brake="single_flight")


async def test_two_processes_never_reflect_on_one_unit_at_once(clean_pg_url, engines):
    a, a_pass, _, _ = _process(engines())
    b, b_pass, b_metrics, _ = _process(engines())
    await a.poll()
    await a_pass.started.wait()
    [(work, _)] = await _rows(clean_pg_url)
    assert work == LANE

    await b.poll()
    assert not b_pass.started.is_set() and _single_flight(b_metrics) == 1

    a_pass.done.set()  # a clean end frees the unit at once
    await a.drain()
    assert await _rows(clean_pg_url) == []
    await b.poll()
    await b_pass.started.wait()
    b_pass.done.set()
    await b.drain()


async def test_a_dead_processes_unit_is_free_again_when_its_hold_expires(clean_pg_url, engines):
    await _sql(clean_pg_url, "INSERT INTO work_hold VALUES (:work, 'dead',"
                             " now() + interval '60 seconds')", work=LANE)
    b, b_pass, b_metrics, _ = _process(engines())
    await b.poll()
    assert not b_pass.started.is_set() and _single_flight(b_metrics) == 1

    await _age(clean_pg_url)
    await b.poll()
    await b_pass.started.wait()
    b_pass.done.set()
    await b.drain()


async def test_a_pass_whose_unit_hold_is_lost_stops_and_writes_nothing_more(
    clean_pg_url, engines, monkeypatch,
):
    monkeypatch.setattr(slots, "_RENEWALS", 1200)  # each 0.05 s, so that the loss is seen at once
    claims = _Claims()
    a, a_pass, _, _ = _process(engines(), claims=claims)
    b, b_pass, _, _ = _process(engines())
    await a.poll()
    await a_pass.started.wait()

    await _age(clean_pg_url)
    await b.poll()  # the peer takes the expired hold and runs
    await b_pass.started.wait()
    await asyncio.wait_for(a.drain(), timeout=5)
    assert claims.settled == [WakeFailed("cancelled")]
    written = a_pass.writes
    await asyncio.sleep(0.05)
    assert a_pass.writes == written
    assert len(await _rows(clean_pg_url)) == 1  # the peer's hold is untouched
    b_pass.done.set()
    await b.drain()
    assert await _rows(clean_pg_url) == []


async def test_a_clean_stop_frees_the_unit_at_once(clean_pg_url, engines):
    a, a_pass, _, _ = _process(engines())
    running = asyncio.create_task(a.run())
    await a_pass.started.wait()
    assert len(await _rows(clean_pg_url)) == 1
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert await _rows(clean_pg_url) == []


async def test_a_unit_hold_that_cannot_be_taken_starts_no_reflection(clean_pg_url, engines):
    claims = _Claims()
    a, a_pass, metrics, holds = _process(engines(), claims=claims, kind=_Counted)
    holds.broken = True
    await a.poll()
    assert claims.claimed == 0 and not a_pass.started.is_set() and _single_flight(metrics) == 0
    holds.broken = False
    await a.poll()  # positive control
    await a_pass.started.wait()
    a_pass.done.set()
    await a.drain()


async def test_no_unit_hold_statement_runs_while_no_unit_is_due(clean_pg_url, engines):
    a, a_pass, _, holds = _process(engines(), claims=_Claims(due=False), kind=_Counted)
    await a.poll()
    assert holds.statements == 0 and not a_pass.started.is_set()


async def test_one_process_without_a_shared_store_reflects_as_before():
    claims, reflection, metrics = _Claims(), _Reflection(), Metrics()
    poller = WakePoller(claims, reflection, metrics, lambda: NOW, config=CognitionConfig())
    await poller.poll()
    await reflection.started.wait()
    await poller.poll()
    assert claims.claimed == 1 and _single_flight(metrics) == 1
    reflection.done.set()
    await poller.drain()
    assert claims.settled == [WakeClosed()]


async def _door(aiohttp_client, routes, holds) -> Any:
    app = build_door(routes=(), identify=lambda auth: _CALLERS.get(auth or ""),
                     record=lambda *_: None, trace_id=lambda: None, operations=routes,
                     identities=holds)
    return await aiohttp_client(app)


@pytest.mark.parametrize(("first", "second"), [("note", "seal"), ("seal", "note")])
async def test_one_identity_sent_to_two_processes_is_never_new_twice(
    clean_pg_url, engines, aiohttp_client, first, second,
):
    notes, seals, routes = owners()
    owner = notes if first == "note" else seals
    owner.gate = asyncio.Event()
    b_holds = _Counted(engines(), work=True)
    a = await _door(aiohttp_client, routes, SqlRoomHolds(engines(), work=True))
    b = await _door(aiohttp_client, routes, b_holds)
    op_id = str(uuid4())
    sent = asyncio.create_task(submit(a, first, op_id))
    await owner.entered.wait()
    after = asyncio.create_task(submit(b, second, op_id))
    await _until(lambda: _waits(b_holds, after))  # the second found the identity held, or not
    owner.gate.set()
    assert (await sent)[1]["outcome"] == "complete"
    status, body = await after
    assert status == 200 and body["outcome"] == "rejected"
    assert notes.applied + seals.applied == [op_id]
    assert await _rows(clean_pg_url) == []  # both answered: nothing is held


async def _waits(holds: _Counted, submission: asyncio.Task) -> bool:
    return holds.statements >= 2 or submission.done()


async def test_a_submission_held_elsewhere_past_the_stated_wait_is_unanswered(
    clean_pg_url, engines,
):
    a = IdentityLocks(SqlRoomHolds(engines(), work=True))
    b = IdentityLocks(SqlRoomHolds(engines(), work=True), wait=0.2)
    identity = ("intake", "miles", str(uuid4()))  # no name that a hash could spell
    async with a.hold(identity):
        [(work, _)] = await _rows(clean_pg_url)
        assert work.startswith("operation:") and identity[2] not in work and "miles" not in work
        with pytest.raises(_UnansweredError):
            async with b.hold(identity):
                pytest.fail("two submissions of one identity both went through")
    async with b.hold(identity):  # positive control: free once the first answered
        pass
    assert await _rows(clean_pg_url) == []


async def test_an_identity_hold_that_cannot_be_taken_leaves_the_submission_unavailable(
    clean_pg_url, engines, aiohttp_client,
):
    notes, seals, routes = owners()
    holds = _Counted(engines(), work=True)
    holds.broken = True
    client = await _door(aiohttp_client, routes, holds)
    status, body = await submit(client, "note", str(uuid4()))
    assert status == 503 and body["outcome"] == "unavailable"
    assert notes.applied == [] and seals.asked == []
    holds.broken = False
    assert (await submit(client, "note", str(uuid4())))[0] == 200  # positive control


async def test_a_cancelled_or_failed_submission_leaves_its_identity_free(
    clean_pg_url, engines, aiohttp_client,
):
    notes, _, routes = owners()
    notes.gate = asyncio.Event()
    locks = IdentityLocks(SqlRoomHolds(engines(), work=True))
    identity = ("intake", "ada", str(uuid4()))
    held = asyncio.Event()

    async def hold_forever():
        async with locks.hold(identity):
            held.set()
            await asyncio.Event().wait()

    holding = asyncio.create_task(hold_forever())
    await held.wait()
    assert len(await _rows(clean_pg_url)) == 1
    holding.cancel()
    with pytest.raises(asyncio.CancelledError):
        await holding
    assert await _rows(clean_pg_url) == [] and locks.held == {}

    notes.gate, notes.raises = None, True
    client = await _door(aiohttp_client, routes, SqlRoomHolds(engines(), work=True))
    assert (await submit(client, "note", str(uuid4())))[0] == 503
    assert await _rows(clean_pg_url) == []


async def test_an_owner_still_working_when_the_hold_nears_its_end_is_stopped_unanswered(
    clean_pg_url, engines, aiohttp_client,
):
    notes, _seals, routes = owners()
    notes.gate = asyncio.Event()  # never answers
    a = await _door(aiohttp_client, routes, SqlRoomHolds(engines(), seconds=0.4, work=True))
    op_id = str(uuid4())
    async with asyncio.timeout(5):
        status, body = await submit(a, "note", op_id)
    assert (status, body["outcome"]) == (503, "unavailable")
    b = await _door(aiohttp_client, routes, SqlRoomHolds(engines(), work=True))
    assert (await submit(b, "seal", op_id))[1]["outcome"] == "complete"  # the first is over
    assert notes.applied == [] and await _rows(clean_pg_url) == []


async def test_a_route_with_one_owner_and_a_read_back_take_no_hold(
    clean_pg_url, engines, aiohttp_client,
):
    notes, _, routes = owners()
    holds = _Counted(engines(), work=True)
    alone = await _door(aiohttp_client, routes[:1], holds)
    op_id = str(uuid4())
    assert (await submit(alone, "note", op_id))[0] == 200
    shared = await _door(aiohttp_client, routes, holds)
    assert (await shared.get(f"{PATH}/{op_id}", headers={"Authorization": "Bearer ada"})).status \
        == 200
    assert holds.statements == 0
    assert (await submit(shared, "seal", str(uuid4())))[0] == 200  # positive control
    assert holds.statements == 2
    assert notes.applied == [op_id]


async def test_a_run_that_broke_off_leaves_its_machine_to_be_ended_by_the_next(
        monkeypatch, tmp_path, clean_pg_url, engines):
    made_up_sign_in(monkeypatch, tmp_path)
    aws, scope = CodeInterpreterWire(tmp_path), computer_unit_scope(UNIT)
    broken, following = (aws.runtime(SqlRoomHolds(engines(), work=True)) for _ in range(2))
    assert (await broken.run(scope=scope, command="true", timeout_s=5)).status is SandboxStatus.OK
    [left] = aws.live
    broken._open[scope].result().keeper.cancel()  # its process is gone: nothing renews or ends it
    assert await _rows(clean_pg_url) == [(f"computer:{scope}", f"machine:{left}")]

    async with following.one_piece_of_work():
        busy = await following.run(scope=scope, command="true", timeout_s=5)
        assert busy.status is SandboxStatus.UNAVAILABLE and "busy" in busy.reason
        assert aws.stopped == []
        await _age(clean_pg_url)
        found = await following.files(scope=scope)
        assert (found.status, aws.stopped) == (SandboxStatus.NOTHING_FOUND, [left])
    assert (aws.live, await _rows(clean_pg_url)) == ({}, [])
