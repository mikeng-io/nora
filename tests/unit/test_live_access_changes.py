"""Access changed on an injected clock: each stream compares what its person may reach at every
fixed check, nothing else moves that comparison, and nothing follows a loss for what was lost.

Access is the real `named_viewable_rooms` over `AuthorityService` with in-memory stores, as in
`test_live_change_streams`, so a room is lost or gained by the statements that decide it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from uuid import uuid4

import pytest

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    Statement,
    Subject,
    authored,
)
from nora.domain.api import Caller, ContractName
from nora.domain.changes import ChangeKind
from nora.domain.documents import WRITTEN_COLLECTIONS, document_change
from nora.domain.managed import OutcomeStatus, PersonLifecycle
from nora.people import identify_person_token
from nora.web.v1.changes import KEEPALIVE, ChangeStream, notice_frame
from tests.fakes import settle
from tests.unit.test_live_change_streams import (
    ROOM_A,
    ROOM_B,
    TIMINGS,
    TOKEN,
    World,
    _addr,
    _open,
    _world,
)

ACCESS = b"".join(notice_frame(ContractName.FILES, c, ChangeKind.ACCESS_CHANGED)
                  for c in ("documents", "exports", "revisions"))
CONTENT = b"".join(notice_frame(ContractName.FILES, c, ChangeKind.CONTENT_CHANGED)
                   for c in WRITTEN_COLLECTIONS)
#: A room gained brings all that the feed tells of it.
GAINED = b"".join(notice_frame(ContractName.FILES, c, ChangeKind.CONTENT_CHANGED)
                  for c in ("documents", "exports", "revisions"))
CHECK = TIMINGS.check
Event = Callable[[World], Awaitable[None]]


def _allow(subject: Subject, room: tuple[str, str]) -> Statement:
    return Statement(subject, Action.VIEW, _addr(room), Effect.ALLOW, authored())


async def _publish(world: World, *, add: tuple[Statement, ...] = (),
                   release: tuple[Statement, ...] = ()) -> None:
    """Change who may view a room; the write reaches Keto even while its reads are failing."""
    down, world.grants.down = world.grants.down, False
    try:
        assert (await world.statements.change(add=add, release=release,
                                              operation_id=f"op-{uuid4()}")
                ).status is OutcomeStatus.COMPLETE
        assert (await world.authority.publish()).status is OutcomeStatus.COMPLETE
    finally:
        world.grants.down = down


async def _alice_loses_a(world: World) -> None:
    await _publish(world, release=(_allow(Identity("alice"), ROOM_A),))


async def _alice_regains_a(world: World) -> None:
    await _publish(world, add=(_allow(Identity("alice"), ROOM_A),))


async def _alice_gains_b(world: World) -> None:
    await _publish(world, add=(_allow(Identity("alice"), ROOM_B),))


async def _bob_loses_b(world: World) -> None:
    await _publish(world, release=(_allow(Identity("bob"), ROOM_B),))


async def _bob_gains_a(world: World) -> None:
    await _publish(world, add=(_allow(Identity("bob"), ROOM_A),))


async def _b_opened_to_anyone(world: World) -> None:
    """The write is whole before the next check; one in flight may refuse or close a stream."""
    await _publish(world, add=(_allow(ANYONE, ROOM_B),))


def _change(room: tuple[str, str]) -> Event:
    async def publish(world: World) -> None:
        world.hub.received(document_change(room, WRITTEN_COLLECTIONS))
    return publish


async def _run(keto: str, events: list[tuple[float, Event]]) -> World:
    """One stream from 0 to past its life, with `events` at their times."""
    world = await _world()
    task = await _open(world)
    world.grants.delay = 2.0 if keto == "slow" else 0.0
    world.grants.down = keto == "failing"
    for at, event in sorted(events, key=lambda pair: pair[0]):
        await world.clock.advance_to(at)
        await event(world)
    await world.clock.advance_to(TIMINGS.life + 1)
    assert task.done()
    return world


def _data(world: World) -> list[tuple[float, bytes]]:
    return [(at, frame) for at, frame in world.frames if frame != KEEPALIVE]


async def test_a_lost_room_is_access_changed_and_a_new_one_content_changed_at_the_fixed_check(
) -> None:
    world = await _world()
    task = await _open(world)
    await world.clock.advance_to(12.0)
    await _alice_loses_a(world)
    await world.clock.advance_to(CHECK - 0.01)
    assert _data(world) == []  # only the fixed check compares
    await world.clock.advance_to(40.0)
    await _alice_gains_b(world)
    await world.clock.advance_to(2 * CHECK + 1)
    assert _data(world) == [(CHECK, ACCESS), (2 * CHECK, GAINED)]
    await world.clock.advance_to(3 * CHECK + 1)  # the same answer again sends nothing
    assert len(_data(world)) == 2 and not task.done()


@pytest.mark.parametrize("keto", ["ok", "slow", "failing"])
@pytest.mark.parametrize("other", [_bob_loses_b, _bob_gains_a, _b_opened_to_anyone])
async def test_another_persons_access_change_leaves_the_frames_of_a_run_without_it(
    keto: str, other: Event,
) -> None:
    control = await _run(keto, [])
    changed = await _run(keto, [(12.0, other), (45.0, other)])
    assert changed.frames == control.frames and changed.closed_at == control.closed_at
    own = await _run(keto, [(12.0, _alice_loses_a)])  # the positive control
    if keto != "failing":
        assert own.frames != control.frames


@pytest.mark.parametrize("keto", ["ok", "slow"])
async def test_a_hidden_change_just_after_the_callers_loss_does_not_bring_the_notice_forward(
    keto: str,
) -> None:
    loss_only = await _run(keto, [(12.0, _alice_loses_a)])
    hidden = [(at, _change(room)) for at in (12.5, 29.5) for room in (ROOM_A, ROOM_B)]
    mixed = await _run(keto, [(12.0, _alice_loses_a), *hidden])
    assert mixed.frames == loss_only.frames and mixed.closed_at == loss_only.closed_at
    assert (CHECK + (2.0 if keto == "slow" else 0.0), ACCESS) in mixed.frames


@pytest.mark.parametrize("keto", ["ok", "slow"])
async def test_a_room_lost_and_regained_between_two_checks_sends_nothing(keto: str) -> None:
    hidden = (13.0, _change(ROOM_B))  # asked about while the room is gone, and moves nothing
    control = await _run(keto, [hidden])
    flapped = await _run(keto, [(12.0, _alice_loses_a), hidden, (15.0, _alice_regains_a)])
    assert flapped.frames == control.frames and _data(flapped) == []
    assert flapped.closed_at == control.closed_at == [TIMINGS.life]  # open until its life ends


async def test_a_suspended_person_with_a_lost_room_is_closed_at_the_check_and_sent_nothing(
) -> None:
    world = await _world()
    task = await _open(world)
    await world.clock.advance_to(12.0)
    await _alice_loses_a(world)
    await world.bindings.set_lifecycle(person_id="alice", lifecycle=PersonLifecycle.SUSPENDED)
    await world.clock.advance_to(CHECK + TIMINGS.check_timeout)
    assert task.done() and world.closed_at == [CHECK] and _data(world) == []


def _reidentify(world: World) -> Callable[[], Awaitable[Caller | None]]:
    async def reidentify() -> Caller | None:
        return await identify_person_token(TOKEN, bindings=world.bindings, sessions=world.sessions)
    return reidentify


async def _caller(world: World) -> Caller:
    caller = await _reidentify(world)()
    assert caller is not None
    return caller


@pytest.mark.parametrize("keto", ["failing", "slow"])
async def test_an_unanswered_baseline_frees_the_slot_and_a_slow_one_holds_the_limit(
    keto: str,
) -> None:
    world = await _world()
    held = await _open(world)
    caller = await _caller(world)
    world.grants.down = keto == "failing"
    world.grants.delay = TIMINGS.check_timeout + 1 if keto == "slow" else 0.0
    before = asyncio.all_tasks()
    opening = asyncio.get_running_loop().create_task(world.hub.open(caller, _reidentify(world)))
    await settle()
    if keto == "slow":
        assert not opening.done() and world.hub._total == 2  # the slot is claimed first
        assert world.hub.claim(caller, _reidentify(world)) is None  # so the limit holds
        await world.clock.advance_to(TIMINGS.check_timeout - 0.01)
        assert not opening.done()
        await world.clock.advance_to(TIMINGS.check_timeout)
    assert await opening is None
    await settle()
    assert world.hub._total == 1 and world.hub._per_person == {"alice": 1}
    assert asyncio.all_tasks() - before == set()  # nothing it asked is still running
    assert not held.done()
    await world.hub.shutdown()


async def _writer(world: World) -> Callable[[bytes], Awaitable[None]]:
    async def write(frame: bytes) -> None:
        world.frames.append((world.clock.time(), frame))
    return write


async def test_a_change_published_while_the_stream_opens_is_not_lost() -> None:
    world = await _world()
    caller = await _caller(world)
    world.grants.delay = 2.0
    opening = asyncio.get_running_loop().create_task(world.hub.open(caller, _reidentify(world)))
    await world.clock.advance_to(1.0)
    world.hub.received(document_change(ROOM_A, WRITTEN_COLLECTIONS))
    await world.clock.advance_to(2.0)
    stream = await opening
    assert isinstance(stream, ChangeStream)
    world.grants.delay = 0.0
    task = asyncio.get_running_loop().create_task(stream.run(await _writer(world)))
    await world.clock.advance_to(5.0)
    assert _data(world) == [(3.0, CONTENT)]  # the first grid point once it runs
    await world.hub.shutdown()
    assert task.done()


async def _loss_during(world: World) -> None:
    """A change in the room is asked about at 29, the room is lost at 29.5, the check is at 30."""
    await world.clock.advance_to(28.5)
    world.hub.received(document_change(ROOM_A, WRITTEN_COLLECTIONS))
    await world.clock.advance_to(29.5)
    await _alice_loses_a(world)
    await world.clock.advance_to(CHECK + TIMINGS.check_timeout + 1)


async def test_a_content_change_already_waiting_is_replaced_by_the_access_change() -> None:
    world = await _world()
    stall = asyncio.Event()
    task = await _open(world, stall=stall)
    for at in (3.0, 5.0):  # the first is being written, the second waits behind it
        await world.clock.advance_to(at)
        world.hub.received(document_change(ROOM_A, WRITTEN_COLLECTIONS))
    await world.clock.advance_to(12.0)
    await _alice_loses_a(world)
    await world.clock.advance_to(CHECK + 1)
    stall.set()
    await settle()
    assert [frame for _, frame in _data(world)] == [CONTENT, ACCESS]
    assert not task.done()
    await world.hub.shutdown()


async def test_an_answer_asked_before_the_loss_and_given_after_it_sends_nothing() -> None:
    world = await _world()
    await _open(world)
    await world.clock.advance_to(28.6)
    world.grants.late = [3.0]  # the decision at 29 is answered then, and returned at 32
    await _loss_during(world)
    assert _data(world) == [(CHECK, ACCESS)]


async def test_a_session_check_in_flight_when_the_loss_is_found_sends_nothing() -> None:
    world = await _world()
    await _open(world)
    await world.clock.advance_to(28.6)
    world.session_late = [3.0]  # the decision at 29 sees the room; its session answers at 32
    await _loss_during(world)
    assert _data(world) == [(CHECK, ACCESS)]


async def test_both_kinds_due_together_for_one_collection_send_one_access_changed() -> None:
    world = await _world()
    await _alice_gains_b(world)  # before the stream opens, so B is in its baseline
    await _open(world)
    await world.clock.advance_to(2.0)
    await _alice_loses_a(world)
    world.grants.down = True
    await world.clock.advance_to(3.0)
    world.hub.received(document_change(ROOM_B, WRITTEN_COLLECTIONS))  # unanswered, so held
    await world.clock.advance_to(29.0)
    world.grants.down = False
    await world.clock.advance_to(2 * CHECK + 1)
    assert _data(world) == [(CHECK, ACCESS)]


async def test_past_the_slow_client_bound_with_an_access_change_waiting_the_stream_closes(
) -> None:
    world = await _world()
    stall = asyncio.Event()
    task = await _open(world, stall=stall)
    for at in (3.0, 4.0, 5.0, 6.0):  # one being written, and the bound's worth waiting
        await world.clock.advance_to(at)
        world.hub.received(document_change(ROOM_A, WRITTEN_COLLECTIONS))
    await world.clock.advance_to(12.0)
    await _alice_loses_a(world)
    await world.clock.advance_to(CHECK - 0.01)
    assert not task.done()
    await world.clock.advance_to(CHECK)
    assert task.done() and world.closed_at == [CHECK]


async def test_closing_a_stream_still_opening_ends_its_wait_for_a_baseline() -> None:
    world = await _world()
    caller = await _caller(world)
    world.grants.delay = 10 * TIMINGS.check_timeout  # never answered unless the clock moves
    opening = asyncio.get_running_loop().create_task(world.hub.open(caller, _reidentify(world)))
    await settle()
    assert not opening.done() and world.hub._total == 1
    await asyncio.wait_for(world.hub.shutdown(), 10)  # the clock never moves
    assert await opening is None
    assert world.clock.time() == 0.0 and world.hub._total == 0
