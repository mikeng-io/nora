"""A person's stop on real Postgres, against the deliveries another process sends.

A and B both view the group room, each holds a direct room, and only B views the hidden room.
"""

# ruff: noqa: F811 - pytest resolves the imported fixtures.

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from nora.domain.api import OperationOutcome, ReadOutcome
from nora.domain.identity import room_handle
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_STIMULUS,
    INTENTION,
    INTENTION_STOP,
    NORA_ACT,
    REGISTRY,
)
from nora.infra.sql.schema import MEMORY_OPERATION
from nora.memory import STOPPED, Act, ActAuthority, ActEnvelope, ActRefused, Outcome
from nora.memory.adapters.condition_matcher import SqlConditionMatcher
from nora.memory.adapters.delivery_arbitration import lock_deliveries
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.app.stops import ThreadStops
from nora.memory.domain.acts import ActIdentity
from nora.memory.domain.operations import MemoryOperationIn
from nora.memory.domain.threads import thread_address
from nora.memory.wire import memory_intake, thread_stops
from tests.builders import HONG_KONG
from tests.infra.test_graph_threads import (
    DM_A,
    A,
    B,
    _Bindings,
    _Graph,
    _reads,
    said_in,
    scenario,  # noqa: F401
    world,  # noqa: F401
)
from tests.infra.test_pass_leftovers import CONTEXT
from tests.infra.test_proactive_claims import DUE, publish_due
from tests.infra.test_retrieval_scope import AT, OTHER_ROOM, ROOM, UNIT
from tests.infra.test_situation_staleness import intention

ONCE = {"kind": "time", "at": DUE.isoformat(), "zone": "UTC"}
DAILY = {**ONCE, "recurrence": {"every": "daily", "count": 5}}


class _Stops:
    """The stop as the public door runs it, over the member engine `graph`."""

    def __init__(self, world: Any, graph: _Graph | None = None) -> None:
        self.engine = world.scenario.engine
        self.graph = graph or _Graph(world.scenario)
        registration = world.acts._registration
        self.effect = thread_stops(self.engine, registration)
        self.use = ThreadStops(
            store=memory_intake(self.engine, registration, zone=HONG_KONG), stopping=self.effect,
            graph=self.graph.engine, bindings=_Bindings(),  # type: ignore[arg-type]
            viewer_access=self.graph.ask,
        )

    async def stop(self, who: str, key: str, *, op: UUID | None = None, unit: str = UNIT,
                   thread: str | None = None) -> Any:
        return await self.use.stop(
            actor=who, operation_id=op or uuid4(), unit=unit,
            thread=thread or thread_address(UNIT, key),
        )

    async def refused(self, who: str, key: str, **changes: Any) -> str:
        """The reason of a stop that applied nothing, checked to have changed nothing."""
        before = await self.held(key)
        answer = await self.stop(who, key, **changes)
        assert answer.outcome is OperationOutcome.REJECTED, answer
        assert await self.held(key) == before
        return str(answer.payload.reason)

    async def held(self, key: str) -> tuple[Any, ...]:
        i = INTENTION.c
        async with self.engine.connect() as conn:
            row = (await conn.execute(sa.select(i.state, i.ending, i.ended_at, i.exposure).where(
                i.id == key))).one_or_none()
            stops = await conn.scalar(sa.select(sa.func.count()).select_from(INTENTION_STOP))
            registered = await conn.scalar(sa.select(sa.func.count()).select_from(REGISTRY).where(
                REGISTRY.c.table_name == INTENTION_STOP.name))
        return (tuple(row) if row else None, stops, registered)

    async def rows(self, table: sa.Table, *where: Any) -> int:
        async with self.engine.connect() as conn:
            return int(await conn.scalar(
                sa.select(sa.func.count()).select_from(table).where(*where)) or 0)


async def _scheduled(world: Any, trigger: Any = ONCE, **op: Any) -> str:
    key: str = await world.intention(
        ROOM, clock=AT, content=op.pop("content", "Remind A"), owed_to=A, delivery="choose_moment",
        trigger=trigger, condition={"form": "act_event", "value": {"own_delivery": True}}, **op)
    await publish_due(world.scenario, key)
    return key


class _Delivery:
    """Nora's runner sending what is due, as another process does: claim, reserve, send."""

    def __init__(self, world: Any) -> None:
        self.claims = SqlProactiveClaims(world.scenario.engine)
        self.acts = world.acts
        self.sent: list[str] = []

    async def claim(self, key: str) -> tuple[Any, Act]:
        due = next(d for d in await self.claims.due_intentions(DUE) if d.intention == key)
        claim = await self.claims.claim(due, DUE)
        assert claim is not None
        context = replace(CONTEXT, pass_id=claim.pass_id, occasion="proactive")
        act = Act(
            ActIdentity("platform.reply", claim.pass_id, 0), "delivery", f"signal:{ROOM}",
            ActAuthority(UNIT, intention=key, room=context.room, pass_context=context),
            "unknown", fulfils=True,
        )
        return claim, act

    async def send(self, act: Act) -> bool:
        async def call() -> str:
            self.sent.append(str(act.authority.intention))
            return "sent"

        try:
            sent = await ActEnvelope(self.acts).perform(act, call, lambda _sent: Outcome("done"))
        except ActRefused as refusal:
            assert str(refusal) == STOPPED
            return False
        return sent is not None


async def test_a_stop_ends_the_intention_dropped_with_the_act_as_its_witness(world, scenario):
    stops = _Stops(world)
    plan = await _scheduled(world, content="Remind A of the bins")
    before = await stops.rows(GRAPH_STIMULUS)
    thread = (await _reads(stops.graph).get_thread(A, thread_id=thread_address(UNIT, plan))).payload
    assert (thread.stoppable, thread.stopped) == (True, False)
    answer = await stops.stop(A, plan)
    assert answer.outcome is OperationOutcome.COMPLETE and answer.payload.reason is None
    async with scenario.engine.connect() as conn:
        row = (await conn.execute(sa.select(INTENTION).where(INTENTION.c.id == plan))).one()
        act = (await conn.execute(sa.select(INTENTION_STOP))).one()
        edge = (await conn.execute(sa.select(EDGE).where(
            EDGE.c.src_id == plan, EDGE.c.type == "closed_by"))).one()
    assert (row.state, row.ending, act.author, act.intention_id) == ("ended", "dropped", A, plan)
    assert edge.dst_id == act.graph_id
    # Withdrawn: nothing is due any more, and the act woke nobody.
    assert await SqlProactiveClaims(scenario.engine).due_intentions(DUE) == ()
    assert await stops.rows(GRAPH_STIMULUS) == before
    # Whoever may view the room reads that it was stopped, and the list no longer holds it.
    for viewer in (A, B):
        reads = _reads(stops.graph)
        shown = (await reads.get_thread(viewer, thread_id=thread_address(UNIT, plan))).payload
        assert (shown.state, shown.ending, shown.stopped, shown.stoppable) == (
            "settled", "dropped", True, False)
        assert (await reads.list_threads(viewer, unit=UNIT)).payload.items == ()


async def test_a_dropped_intention_nobody_stopped_does_not_read_stopped(world, scenario):
    plan = await world.intention(ROOM, content="Dropped by its rule", owed_to=A)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == plan).values(
            state="ended", ending="dropped", ended_at=datetime.now(UTC)))
    shown = (await _reads(_Graph(scenario)).get_thread(
        A, thread_id=thread_address(UNIT, plan))).payload
    assert (shown.ending, shown.stopped) == ("dropped", False)


async def test_a_stop_ends_the_watches_of_what_it_ends(world, scenario):
    plan = await world.intention(ROOM, content="Watch the price", owed_to=A)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(INTENTION.c.id == plan).values(
            form="maintain", done_when_form=None, done_when=None, holds_while_form="predicate",
            holds_while={"graph_id": "x", "path": ["y"], "equals": 1}))
    said = await world.message("msg-page", "The page")
    await world.edge(plan, said, "watches")
    stops = _Stops(world)
    assert (await stops.stop(A, plan)).outcome is OperationOutcome.COMPLETE
    assert await stops.rows(EDGE, EDGE.c.type == "watches", EDGE.c.state == "live") == 0


async def test_a_repeat_changes_nothing_and_answers_the_first_record(world):
    stops = _Stops(world)
    plan = await world.intention(ROOM, content="Remind A", owed_to=A)
    other = await world.intention(ROOM, content="Another", owed_to=A)
    op = uuid4()
    first, second = await asyncio.gather(*(stops.stop(A, plan, op=op) for _ in range(2)))
    assert first.outcome is second.outcome is OperationOutcome.COMPLETE
    assert first.payload == second.payload == (await stops.stop(A, plan, op=op)).payload
    assert (await stops.held(plan))[1:] == (1, 1)
    assert await stops.rows(MEMORY_OPERATION) == 1
    # A new send of the same wish, and the first id with another effect, change nothing either.
    assert await stops.refused(A, plan) == "already_ended"
    assert await stops.refused(A, other, op=op) == "operation_conflict"


async def test_what_is_not_owed_to_the_caller_alone_is_refused_with_its_reason(world):
    stops = _Stops(world)
    theirs = await world.intention(ROOM, content="Remind B", owed_to=B)
    everyones = await world.intention(ROOM, content="Plan the dinner", owed_to="nora")
    said = await world.message("msg-1", "Dinner on Friday?")
    situation = await world.situation("Dinner on Friday", ROOM, (said,))
    reads = _reads(stops.graph)
    for key, reason in ((theirs, "owed_to_someone_else"), (everyones, "owed_to_no_one_person"),
                        (situation, "owed_to_no_one_person")):
        assert await stops.refused(A, key) == reason
        shown = (await reads.get_thread(A, thread_id=thread_address(UNIT, key))).payload
        assert shown.stoppable is False
    assert {t.text: t.stoppable for t in (await reads.list_threads(B, unit=UNIT)).payload.items} \
        == {"Remind B": True, "Plan the dinner": False, "Dinner on Friday": False}


async def test_an_alert_about_a_person_is_theirs_to_stop_whoever_asked_for_it(world):
    """agenda/README.md: the person whose acts the delivery trigger waits for."""
    stops, nora = _Stops(world), _Delivery(world)
    said = {"kind": "condition", "form": "identity_event",
            "value": {"identity_id": B, "platform": "signal", "room": ROOM, "text": "I am off"}}
    alert = await world.intention(
        ROOM, content="Say when B leaves", owed_to=A, delivery="choose_moment", trigger=said)
    step = await _scheduled(world, content="Tell A the bus times", serves=[alert])
    # No later delivery is made into a private chat yet, so this one is written as it would be.
    hidden = "alert-in-private"
    await intention(world.scenario, hidden, exposure="external", origin_room=said_in(DM_A),
                    content="Say when B leaves, to A alone", owed_to=A, identities=[A],
                    delivery_mode="choose_moment", trigger=said)
    shown = {t.anchor: t.stoppable
             for t in (await _reads(stops.graph).list_threads(B, unit=UNIT)).payload.items}
    assert shown == {alert: True}
    assert await stops.refused(B, hidden) == "no_such_thread"
    assert (await stops.stop(B, alert)).outcome is OperationOutcome.COMPLETE
    assert (await stops.held(alert))[0][:2] == ("ended", "dropped")
    # What else was asked for is not theirs to end: it waits for Nora to reconsider it.
    assert (await stops.held(step))[0][0] == "open"
    assert step not in {due.intention for due in await nora.claims.due_intentions(DUE)}


async def test_a_direct_rooms_intention_is_stopped_by_its_holder_only(world):
    stops = _Stops(world)
    private = await world.intention(DM_A, content="Remind A privately", owed_to=A)
    misdirected = await world.intention(DM_A, content="A asks about B", owed_to=B)
    assert await stops.refused(B, private) == "no_such_thread"
    assert await stops.refused(B, misdirected) == "no_such_thread"
    assert (await stops.stop(A, private)).outcome is OperationOutcome.COMPLETE
    read = await _reads(stops.graph).get_thread(A, thread_id=thread_address(UNIT, private))
    assert read.payload.stopped is True
    read = await _reads(stops.graph).get_thread(B, thread_id=thread_address(UNIT, private))
    assert read.outcome is ReadOutcome.NOTHING_FOUND


async def test_a_thread_the_caller_cannot_see_answers_as_one_that_does_not_exist(world):
    stops = _Stops(world)
    hidden = await world.intention(OTHER_ROOM, content="Owed to A, said elsewhere", owed_to=A)
    matter = await world.intention(ROOM, content="The matter", owed_to=A)
    step = await world.intention(ROOM, content="A step", owed_to=A, serves=[matter])
    answers = [
        await stops.refused(A, hidden), await stops.refused(A, "intention:unknown"),
        await stops.refused(A, hidden, thread="not-an-address"),
        await stops.refused(A, step),  # part of a thread, and no thread of its own
        await stops.refused(A, hidden, unit="another-unit"),
        # Owed to A here, and named as another unit's.
        await stops.refused(A, matter, thread=thread_address("another-unit", matter)),
    ]
    assert answers == ["no_such_thread"] * 6


async def test_an_intention_that_already_ended_keeps_its_ending(world):
    stops = _Stops(world)
    asked = await world.closable(ROOM, A, content="Ask A who comes", owed_to=A)
    await world.close(ROOM, asked, await world.message("msg-answer", "Four of us"))
    assert await stops.refused(A, asked) == "already_ended"
    assert (await stops.held(asked))[0][1] == "achieved"


async def test_an_earlier_address_stops_the_revision_that_holds_now(world):
    stops = _Stops(world)
    first = await world.intention(ROOM, content="Remind A", owed_to=A)
    latest = await world.intention(
        ROOM, op="revise", base=first, content="Remind A later", owed_to=A)
    assert (await stops.stop(A, first)).outcome is OperationOutcome.COMPLETE
    assert (await stops.held(latest))[0][:2] == ("ended", "dropped")


async def test_a_revision_made_while_a_stop_is_decided_is_the_one_stopped(world):
    stops = _Stops(world)
    first = await world.intention(ROOM, content="Remind A", owed_to=A)
    revised: list[str] = []
    real = stops.effect.stop

    async def between(record: Any, **asked: Any) -> Any:
        if not revised:
            revised.append(await world.intention(
                ROOM, op="revise", base=first, content="Remind A later", owed_to=A))
        return await real(record, **asked)

    stops.effect.stop = between  # type: ignore[method-assign]
    assert (await stops.stop(A, first)).outcome is OperationOutcome.COMPLETE
    assert (await stops.held(revised[0]))[0][:2] == ("ended", "dropped")


async def test_access_that_changes_while_it_is_decided_leaves_nothing_recorded(world, scenario):
    graph = _Graph(scenario)
    stops = _Stops(world, graph)
    plan = await world.intention(ROOM, content="Remind A", owed_to=A)
    before = await stops.held(plan)
    graph.change_on = graph.calls + 2
    assert (await stops.stop(A, plan)).outcome is OperationOutcome.UNAVAILABLE
    assert await stops.held(plan) == before and await stops.rows(MEMORY_OPERATION) == 0


async def test_a_stop_that_was_first_withholds_the_delivery_already_claimed(world):
    stops, nora = _Stops(world), _Delivery(world)
    plan = await _scheduled(world)
    claim, act = await nora.claim(plan)
    assert (await stops.stop(A, plan)).outcome is OperationOutcome.COMPLETE
    assert await nora.send(act) is False
    await nora.claims.settle(claim, DUE)
    assert nora.sent == [] and await stops.rows(NORA_ACT) == 0


async def test_a_delivery_waits_for_a_stop_that_is_committing(world, scenario):
    stops, nora = _Stops(world), _Delivery(world)
    plan = await _scheduled(world)
    _, act = await nora.claim(plan)
    async with scenario.engine.connect() as conn, conn.begin():
        written = await stops.effect._stop_in(conn, _record(plan), plan, A, datetime.now(UTC))
        assert written.status == "written"
        sending = asyncio.create_task(nora.send(act))
        # The send is waiting for the lock in Postgres while the stop has not committed.
        async with asyncio.timeout(20):
            while not await _lock_awaited(scenario):  # noqa: ASYNC110 - Postgres says it
                await asyncio.sleep(0.01)
        assert nora.sent == []
    assert await sending is False and nora.sent == []


def _record(plan: str) -> MemoryOperationIn:
    return MemoryOperationIn(A, uuid4(), "stop", UNIT, thread_address(UNIT, plan), "0" * 64,
                             "complete")


async def test_a_stop_waits_for_the_row_before_it_takes_the_units_lock(world, scenario):
    """As admission takes them; and whoever holds the row, such as a page being fetched, holds
    up no other delivery of the unit through a stop that waits."""
    stops, nora = _Stops(world), _Delivery(world)
    plan, other = await _scheduled(world), await _scheduled(world, content="Another")
    _, act = await nora.claim(other)
    async with scenario.engine.connect() as holder, holder.begin():
        await holder.execute(sa.select(INTENTION.c.id).where(
            INTENTION.c.id == plan).with_for_update())
        stopping = asyncio.create_task(stops.stop(A, plan))
        async with asyncio.timeout(20):
            while not await _row_awaited(scenario):  # noqa: ASYNC110 - Postgres says it
                await asyncio.sleep(0.01)
            assert await nora.send(act)
            await lock_deliveries(holder, UNIT)  # no deadlock: the stop holds nothing yet
    assert (await stopping).outcome is OperationOutcome.COMPLETE


async def _row_awaited(scenario: Any) -> bool:
    async with scenario.engine.connect() as conn:
        return bool(await conn.scalar(sa.text(
            "SELECT EXISTS (SELECT FROM pg_locks JOIN pg_stat_activity USING (pid) "
            "WHERE datname = current_database() AND locktype = 'transactionid' "
            "AND NOT granted)")))


async def _lock_awaited(scenario: Any) -> bool:
    async with scenario.engine.connect() as conn:
        return bool(await conn.scalar(sa.text(
            "SELECT EXISTS (SELECT FROM pg_locks JOIN pg_stat_activity USING (pid) "
            "WHERE datname = current_database() AND locktype = 'advisory' AND NOT granted)")))


async def test_a_delivery_that_was_first_goes_out_and_the_stop_says_so(world, scenario):
    stops, nora = _Stops(world), _Delivery(world)
    once, daily = await _scheduled(world), await _scheduled(world, DAILY, content="Each day")
    for key in (once, daily):
        claim, act = await nora.claim(key)
        assert await nora.acts.reserve(act)
        assert await stops.refused(A, key) == "being_delivered"
        await nora.acts.observe(act, Outcome("done"))
        assert await stops.refused(A, key) == "being_delivered"
        await nora.claims.settle(claim, DUE)
    # What one delivery fulfils was achieved by it; a series goes on, so it can be stopped now.
    assert await stops.refused(A, once) == "being_delivered"
    assert (await stops.stop(A, daily)).outcome is OperationOutcome.COMPLETE
    await SqlConditionMatcher(scenario.engine, scenario.graph).run_once(unit=UNIT)
    assert (await stops.held(once))[0][:2] == ("ended", "achieved")


async def test_a_send_that_failed_leaves_the_intention_to_be_stopped(world):
    stops, nora = _Stops(world), _Delivery(world)
    plan = await _scheduled(world)
    _, act = await nora.claim(plan)
    assert await nora.acts.reserve(act)
    await nora.acts.observe(act, Outcome("failed"))
    assert (await stops.stop(A, plan)).outcome is OperationOutcome.COMPLETE


@pytest.mark.parametrize("sent_first", [True, False])
async def test_a_step_of_the_thread_is_settled_with_the_stop_too(world, sent_first):
    stops, nora = _Stops(world), _Delivery(world)
    plan = await world.intention(ROOM, content="The matter", owed_to=A)
    step = await _scheduled(world, serves=[plan])
    _, act = await nora.claim(step)
    if sent_first:
        assert await nora.acts.reserve(act)
        assert await stops.refused(A, plan) == "being_delivered"
        return
    assert (await stops.stop(A, plan)).outcome is OperationOutcome.COMPLETE
    assert await nora.send(act) is False and nora.sent == []


async def test_a_stop_and_a_delivery_of_the_same_second_have_one_winner(world):
    stops, nora = _Stops(world), _Delivery(world)
    keys = [await _scheduled(world, content=f"Remind A {n}") for n in range(8)]
    acts = {key: (await nora.claim(key))[1] for key in keys}

    async def race(key: str, stop_leads: bool) -> tuple[str, bool]:
        async def late(work: Any, leads: bool) -> Any:
            await asyncio.sleep(0 if leads else 0.02)
            return await work

        stopped, sent = await asyncio.gather(
            late(stops.stop(A, key), stop_leads), late(nora.send(acts[key]), not stop_leads))
        return str(stopped.payload.reason or stopped.outcome.value), sent

    for n, key in enumerate(keys):
        said, sent = await race(key, n % 2 == 0)
        assert (said, sent) in {("complete", False), ("being_delivered", True)}, (said, sent)
        assert (key in nora.sent) is sent
        assert (await stops.held(key))[0][0] == ("open" if sent else "ended")


async def test_a_room_lists_its_own_threads_and_an_unseen_one_does_not_exist(world, scenario):
    await world.intention(ROOM, content="Said in the group")
    await world.intention(OTHER_ROOM, content="Said in the hidden room")
    await world.intention(DM_A, content="Said to Nora alone")
    reads = _reads(_Graph(scenario))
    group, hidden, direct = (
        room_handle(said_in(room)) for room in (ROOM, OTHER_ROOM, DM_A))

    async def texts(viewer: str, room: str) -> list[str | None] | None:
        page = await reads.list_threads(viewer, unit=UNIT, room=room)
        return None if page.payload is None else [t.text for t in page.payload.items]

    assert await texts(A, group) == ["Said in the group"]
    assert await texts(B, hidden) == ["Said in the hidden room"]
    for viewer, room in ((A, hidden), (A, "room:unknown"), (A, direct), (B, direct)):
        page = await reads.list_threads(viewer, unit=UNIT, room=room)
        assert (page.outcome, page.payload) == (ReadOutcome.NOTHING_FOUND, None)


async def test_a_direct_room_and_another_units_room_name_no_threads_even_when_granted(
    world, scenario,
):
    await world.intention(DM_A, content="Said to Nora alone")
    await world.intention(OTHER_ROOM, content="Said in the other room")
    graph = _Graph(scenario)
    granted = (("signal", ROOM), ("signal", DM_A), ("signal", OTHER_ROOM))
    graph.scopes[A] = replace(graph.scopes[A], rooms=frozenset(granted), room_units={
        **dict.fromkeys(granted, UNIT), ("signal", OTHER_ROOM): "another-unit"})
    for room in (DM_A, OTHER_ROOM):
        page = await _reads(graph).list_threads(
            A, unit=UNIT, room=room_handle(said_in(room)))
        assert (page.outcome, page.payload) == (ReadOutcome.NOTHING_FOUND, None)


async def test_a_rooms_threads_are_paged_in_the_same_order(world, scenario):
    for n in range(5):
        await world.intention(ROOM, content=f"Matter {n}", deadline=(
            datetime.now(UTC) + timedelta(days=n + 1)).isoformat())
    reads, seen, cursor = _reads(_Graph(scenario)), [], None
    while True:
        page = (await reads.list_threads(
            A, unit=UNIT, room=room_handle(f"signal:{ROOM}"), cursor=cursor, limit=2)).payload
        seen += [t.text for t in page.items]
        cursor = page.next_cursor
        if cursor is None:
            break
    assert seen == [f"Matter {n}" for n in range(5)]
