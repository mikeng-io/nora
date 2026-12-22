"""Live change streams on an injected clock: a change the person may not see leaves the exact
frames and their times of a run with no write, and every check keeps its fixed schedule.

Access is the real `named_viewable_rooms` over `AuthorityService` with in-memory stores, and the
session check is the door's own `identify_person_token`, so the rooms a person is named in, left
or shares with anyone are decided by the code that decides them in production.
"""

from __future__ import annotations

import asyncio
import functools
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.documents import DocumentChangeAudience
from nora.documents.domain.changes import NamedRoomsView
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.api import Caller, ContractName
from nora.domain.authentication import PersonSession
from nora.domain.changes import Change, ChangeKind
from nora.domain.documents import WRITTEN_COLLECTIONS, document_change
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.people import AuthorityService, identify_person_token, named_viewable_rooms
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from nora.web.v1 import ChangeHub, ChangeTimings
from nora.web.v1.changes import KEEPALIVE, notice_frame
from tests.fakes import ManualClock, settle

CONTENT = ChangeKind.CONTENT_CHANGED

TIMINGS = ChangeTimings(
    keepalive=10.0, decide=1.0, check=30.0, check_timeout=5.0, life=100.0,
    per_person=2, total=3, slow_bound=3,
)
ROOM_A = ("signal", "room-a")  # names alice
ROOM_B = ("signal", "room-b")  # names bob only
ROOM_OPEN = ("signal", "room-open")  # open to anyone, so it names nobody
ROOM_LEFT = ("signal", "room-left")  # alice was named, then left
TOKEN = "synthetic-live-change-token-a"  # noqa: S105 — synthetic test fixture
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


def _addr(room: tuple[str, str]) -> ResourceAddress:
    return ResourceAddress(ResourceKind.GROUP_ROOM, f"{room[0]}/{room[1]}")


class _SlowGrants(FakeGrantStore):
    """Keto that answers only after `delay` seconds of the injected clock; while `late` holds
    waits, each question is answered when asked but returned only after the next of them."""

    def __init__(self, clock: ManualClock) -> None:
        super().__init__()
        self.clock = clock
        self.delay = 0.0
        self.late: list[float] = []

    async def ask(self, questions: Any, registry: Any) -> Any:
        if self.late:
            wait = self.late.pop(0)
            answer = await super().ask(questions, registry)
            await self.clock.sleep_until(self.clock.time() + wait)
            return answer
        if self.delay:
            await self.clock.sleep_until(self.clock.time() + self.delay)
        return await super().ask(questions, registry)


@dataclass
class World:
    clock: ManualClock
    hub: ChangeHub
    bindings: FakeBindingStore
    sessions: FakeSessionAuthority
    grants: _SlowGrants
    statements: FakeStatementRecord
    authority: AuthorityService
    frames: list[tuple[float, bytes]] = field(default_factory=list)
    session_late: list[float] = field(default_factory=list)  # waits before session answers
    closed_at: list[float] = field(default_factory=list)


async def _person(bindings: FakeBindingStore, person_id: str) -> None:
    await bindings.register(
        person=ManagedPerson(person_id=person_id, lifecycle=PersonLifecycle.ACTIVE,
                             display_name=person_id.title()),
        account=ManagedAccount(
            account_id=f"acct-{person_id}", person_id=person_id, platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", f"sig-{person_id}")}),
            state=AccountState.BOUND,
        ),
    )


async def _world() -> World:
    clock = ManualClock()
    scopes = {room: Scope(ScopeKind.ROOM, room_scope_id(*room))
              for room in (ROOM_A, ROOM_B, ROOM_OPEN, ROOM_LEFT)}
    topology = FakeTopologySource(
        rooms={scope.id: ("family", room == ROOM_OPEN) for room, scope in scopes.items()},
        units={"family": "home"}, workspaces={"home"},
    )
    bindings, statements, grants = FakeBindingStore(), FakeStatementRecord(), _SlowGrants(clock)
    authority = AuthorityService(bindings, statements, grants, topology)
    sessions = FakeSessionAuthority()
    for person in ("alice", "bob"):
        await _person(bindings, person)
    sessions.mint(TOKEN, PersonSession(
        session_id="sess-alice", external_id="alice", authenticated_at=NOW,
        expires_at=NOW + timedelta(days=1), methods=("code",),
    ))
    left = Statement(Identity("alice"), Action.VIEW, _addr(ROOM_LEFT), Effect.ALLOW, authored())
    assert (await statements.change(add=(
        Statement(Identity("alice"), Action.VIEW, _addr(ROOM_A), Effect.ALLOW, authored()),
        Statement(Identity("bob"), Action.VIEW, _addr(ROOM_B), Effect.ALLOW, authored()),
        left,
    ), operation_id="seed")).status is OutcomeStatus.COMPLETE
    assert (await statements.change(release=(left,), operation_id="alice-leaves")).status \
        is OutcomeStatus.COMPLETE
    assert (await authority.publish()).status is OutcomeStatus.COMPLETE
    named = functools.partial(named_viewable_rooms, topology=topology, authority=authority)
    assert await named("alice") == frozenset({ROOM_A})  # the rule, read from the real code
    hub = ChangeHub({ContractName.DOCUMENTS: DocumentChangeAudience(named)}, TIMINGS, clock)
    hub.listening(True)
    return World(clock, hub, bindings, sessions, grants, statements, authority)


async def _open(world: World, *, stall: asyncio.Event | None = None) -> asyncio.Task[None]:
    async def reidentify() -> Caller | None:
        found = await identify_person_token(TOKEN, bindings=world.bindings, sessions=world.sessions)
        if world.session_late:
            await world.clock.sleep_until(world.clock.time() + world.session_late.pop(0))
        return found

    caller = await reidentify()
    assert caller is not None
    stream = await world.hub.open(caller, reidentify)
    assert stream is not None

    async def write(frame: bytes) -> None:
        if stall is not None:
            await stall.wait()
        world.frames.append((world.clock.time(), frame))

    task = asyncio.get_running_loop().create_task(stream.run(write))
    task.add_done_callback(lambda _t: world.closed_at.append(world.clock.time()))
    await settle()
    return task


class _SlowNobody:
    """Another contract's audience: it answers after 3 s of the injected clock and shows nothing."""

    def __init__(self, clock: ManualClock) -> None:
        self.clock = clock

    async def reach(self, person_id: str) -> Any:
        await self.clock.sleep_until(self.clock.time() + 3.0)
        return NamedRoomsView(frozenset())


async def _run(*, keto: str, writes: list[tuple[float, Change]], other: bool = False) -> World:
    """One stream from 0 to past its life; `writes` are published at their times."""
    world = await _world()
    task = await _open(world)
    if other:
        world.hub.audiences[ContractName.GRAPH] = _SlowNobody(world.clock)
    world.grants.delay = 2.0 if keto == "slow" else 0.0
    world.grants.down = keto == "failing"
    for at, change in writes:
        await world.clock.advance_to(at)
        world.hub.received(change)
    await world.clock.advance_to(TIMINGS.life + 1)
    assert task.done()
    return world


def _hidden(room: tuple[str, str], burst: bool) -> list[tuple[float, Change]]:
    count = TIMINGS.slow_bound + 5 if burst else 1
    return [(3.0 + i, document_change(room, WRITTEN_COLLECTIONS)) for i in range(count)]


@pytest.mark.parametrize("keto", ["ok", "slow", "failing"])
@pytest.mark.parametrize("burst", [False, True])
@pytest.mark.parametrize("room", [ROOM_B, ROOM_OPEN, ROOM_LEFT])
async def test_a_change_the_person_may_not_see_leaves_the_frames_of_a_run_with_no_write(
    room: tuple[str, str], burst: bool, keto: str,
) -> None:
    control = await _run(keto=keto, writes=[])
    hidden = await _run(keto=keto, writes=_hidden(room, burst))
    assert hidden.frames == control.frames
    assert hidden.closed_at == control.closed_at
    visible = await _run(keto=keto, writes=_hidden(ROOM_A, burst))  # the positive control
    if keto != "failing":
        assert visible.frames != control.frames


VISIBLE = document_change(ROOM_A, WRITTEN_COLLECTIONS)
ORDERS = {
    "hidden_then_visible": "HV",
    "visible_then_hidden": "VH",
    "interleaved": "HVHVH",
}


def _sequence(order: str, hidden: Change) -> list[tuple[float, Change]]:
    """Changes 0.6 s apart from 2.5 s: closer together than slow access takes to answer."""
    return [(2.5 + 0.6 * i, VISIBLE if kind == "V" else hidden) for i, kind in enumerate(order)]


@pytest.mark.parametrize("keto", ["ok", "slow", "failing"])
@pytest.mark.parametrize("order", list(ORDERS))
@pytest.mark.parametrize("room", [ROOM_B, ROOM_OPEN, ROOM_LEFT])
async def test_a_hidden_change_never_moves_a_visible_one(
    room: tuple[str, str], order: str, keto: str,
) -> None:
    writes = _sequence(ORDERS[order], document_change(room, WRITTEN_COLLECTIONS))
    control = await _run(keto=keto, writes=[(at, c) for at, c in writes if c == VISIBLE])
    mixed = await _run(keto=keto, writes=writes)
    assert mixed.frames == control.frames
    assert mixed.closed_at == control.closed_at
    if keto != "failing":  # the positive control: the visible ones were sent
        assert any(frame.startswith(b"data: ") for _, frame in control.frames)


@pytest.mark.parametrize("order", list(ORDERS))
async def test_a_hidden_change_of_another_contract_never_moves_a_visible_one(order: str) -> None:
    hidden = Change(ContractName.GRAPH, ("claims",), ("family",))
    writes = _sequence(ORDERS[order], hidden)
    control = await _run(keto="ok", other=True,
                         writes=[(at, c) for at, c in writes if c == VISIBLE])
    mixed = await _run(keto="ok", other=True, writes=writes)
    assert mixed.frames == control.frames and mixed.closed_at == control.closed_at
    assert any(frame.startswith(b"data: ") for _, frame in control.frames)


async def test_a_visible_change_sends_one_notice_per_collection_and_keepalives_keep_time() -> None:
    world = await _world()
    task = await _open(world)
    await world.clock.advance_to(3.0)
    world.hub.received(document_change(ROOM_A, WRITTEN_COLLECTIONS))
    world.hub.received(document_change(ROOM_A, ("documents",)))
    await world.clock.advance_to(25.0)
    assert world.frames == [  # decided at the grid point after it arrived
        (4.0, notice_frame(ContractName.DOCUMENTS, "documents", CONTENT)
         + notice_frame(ContractName.DOCUMENTS, "revisions", CONTENT)),
        (10.0, KEEPALIVE),
        (20.0, KEEPALIVE),
    ]
    await world.clock.advance_to(TIMINGS.life)
    assert task.done() and world.closed_at == [TIMINGS.life]


async def _end_session(world: World) -> None:
    world.sessions.end("sess-alice")


async def _suspend(world: World) -> None:
    await world.bindings.set_lifecycle(person_id="alice", lifecycle=PersonLifecycle.SUSPENDED)


async def _hold(world: World) -> None:
    world.bindings.identity_holds.add(("alice", "op-hold"))


async def _merged(world: World) -> None:
    out = await world.bindings.consolidate(survivor="bob", former="alice")
    assert out.status is OutcomeStatus.COMPLETE


async def _kratos_down(world: World) -> None:
    world.sessions.down = True


async def _keto_down(world: World) -> None:
    world.grants.down = True


@pytest.mark.parametrize("end", [_end_session, _suspend, _hold, _merged, _kratos_down, _keto_down])
async def test_an_ended_session_or_lost_access_closes_the_stream_at_the_next_fixed_check(
    end: Any,
) -> None:
    world = await _world()
    task = await _open(world)
    await world.clock.advance_to(12.0)
    await end(world)
    await world.clock.advance_to(TIMINGS.check - 0.5)
    assert not task.done()
    await world.clock.advance_to(TIMINGS.check + TIMINGS.check_timeout)
    assert task.done() and world.closed_at == [TIMINGS.check]
    assert world.frames == [(10.0, KEEPALIVE), (20.0, KEEPALIVE)]


@pytest.mark.parametrize(("end", "closes_at"), [
    (_end_session, 5.0), (_kratos_down, 5.0),  # the grid point after it arrived at 4 s
    # Access for a suspended or held person cannot be answered, so the fixed check decides.
    (_suspend, TIMINGS.check), (_hold, TIMINGS.check),
])
async def test_a_visible_change_after_the_session_ended_sends_nothing_and_closes(
    end: Any, closes_at: float,
) -> None:
    world = await _world()
    task = await _open(world)
    await end(world)
    await world.clock.advance_to(4.0)
    world.hub.received(document_change(ROOM_A, WRITTEN_COLLECTIONS))
    await world.clock.advance_to(TIMINGS.check + TIMINGS.check_timeout)
    assert task.done() and world.closed_at == [closes_at]
    assert all(frame == KEEPALIVE for _, frame in world.frames)


async def test_a_change_unanswerable_at_first_is_decided_at_the_next_fixed_check() -> None:
    world = await _world()
    task = await _open(world)
    world.grants.down = True
    world.hub.received(document_change(ROOM_A, ("documents",)))
    await world.clock.advance_to(15.0)
    world.grants.down = False
    await world.clock.advance_to(TIMINGS.check)
    assert not task.done()
    documents = notice_frame(ContractName.DOCUMENTS, "documents", CONTENT)
    assert (TIMINGS.check, documents) in world.frames
    assert all(frame == KEEPALIVE for at, frame in world.frames if at < TIMINGS.check)


async def test_a_stalled_client_holds_no_one_else_and_is_closed_past_its_bound() -> None:
    world = await _world()
    stall = asyncio.Event()
    stalled = await _open(world, stall=stall)
    flowing = await _open(world)
    for n in range(TIMINGS.slow_bound + 2):
        world.hub.received(document_change(ROOM_A, WRITTEN_COLLECTIONS))  # returns at once
        await world.clock.advance_to(1.0 + n)
        if n == 0:
            assert len(world.frames) == 1  # the flowing stream's notices
            assert not stalled.done()
    assert stalled.done() and not flowing.done()
    stall.set()
    await world.hub.shutdown()
    assert flowing.done()


async def test_a_person_past_their_limit_is_refused_and_shutdown_leaves_no_task() -> None:
    world = await _world()
    before = asyncio.all_tasks()
    tasks = [await _open(world) for _ in range(TIMINGS.per_person)]
    caller = await identify_person_token(TOKEN, bindings=world.bindings, sessions=world.sessions)
    assert caller is not None and await world.hub.open(caller, lambda: caller) is None
    await world.hub.shutdown()
    await settle()
    assert all(task.done() for task in tasks)
    assert asyncio.all_tasks() - before == set()
