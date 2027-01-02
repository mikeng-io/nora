"""Reflection yields to a held engagement slot for the intention's policy room."""

import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.egress import LeakGuard
from nora.app.composition_fire import _tell_about_lost_jobs
from nora.app.graph_observe import graph_observe
from nora.app.wake_rooms import WakeRoomSlots
from nora.doctrine.loader import Doctrine
from nora.domain.identity import PlatformIdentity
from nora.engagement.slots import ConversationSlots
from nora.engagement.stages import admission as engagement
from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.room_holds import SqlRoomHolds
from nora.memory import Refusal, Unavailable, WakeFailed, parse_intention_operation
from nora.memory.domain.admission_ports import Stored
from nora.memory.domain.admission_proposals import AddEdge, CreateIntention, Link, Scope
from nora.memory.wire import admission
from nora.obs.metrics import Metrics
from nora.tag import Debounce
from tests.builders import HONG_KONG
from tests.infra.test_cognitive_graph_admission import _rows
from tests.infra.test_pass_leftovers import CONTEXT, MESSAGE, opening
from tests.infra.test_proactive_claims import claim_rows
from tests.infra.test_retrieval_scope import AT, PERSON, ROOM
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_claims import ORIGIN, stimulus
from tests.infra.test_wake_pass import tick, worker
from tests.unit.test_compute_poller import _pending_job

ALIAS = "generated-non-primary-room-id"
SUBJECT = "generated-intention"
WAKE = replace(CONTEXT, occasion="wake", writer="cognition")
KEY = ("signal", ROOM)


def with_alias(scenario):
    rooms = tuple(
        replace(room, ids=room.ids | {ALIAS}) if room.primary_id == ROOM else room
        for room in scenario.policy.rooms()
    )
    scenario.policy = replace(scenario.policy, conversations=rooms, _by_id={
        (room.platform, room_id): room for room in rooms for room_id in room.ids
    })


def slots(scenario):
    return ConversationSlots(maxlen=3, spawn=asyncio.create_task, policy=scenario.policy)


def service(scenario, room_slots, **more):
    guard = LeakGuard(Doctrine((), "", "", "fixture", "", 0), "fixture-canary")
    return admission(
        scenario.engine, scenario.persons, scenario.policy, guard, content_checks=False,
        room_slots=WakeRoomSlots(scenario.policy, room_slots), **more, zone=HONG_KONG,
    )


async def revise(admitter, context=WAKE):
    proposal = parse_intention_operation(opening(op="revise", base=SUBJECT), context,
                                         zone=HONG_KONG)
    assert not isinstance(proposal, Refusal)
    [outcome] = (await admitter.admit((proposal,), context, (SUBJECT,))).outcomes
    return outcome


async def test_a_held_room_refuses_wake_revisions_until_release(scenario):
    await intention(scenario, SUBJECT, origin_room=ORIGIN)
    room_slots = slots(scenario)
    room_slots.acquire(KEY)
    admitter = service(scenario, room_slots)
    assert await revise(admitter) == Refusal("room_busy", "origin_room")
    await room_slots.release_and_dispatch(KEY)
    assert isinstance(await revise(admitter), Stored)


async def test_a_unit_scope_intention_is_never_busy(scenario):
    await intention(scenario, SUBJECT, origin_room=None)
    room_slots = slots(scenario)
    room_slots.acquire(KEY)
    assert isinstance(await revise(service(scenario, room_slots)), Stored)


async def test_an_intention_stored_under_an_alias_resolves_to_the_held_primary_slot(scenario):
    with_alias(scenario)
    await intention(scenario, SUBJECT, origin_room=f"signal:{ALIAS}")
    room_slots = slots(scenario)
    room_slots.acquire(KEY)
    assert await revise(service(scenario, room_slots)) == Refusal("room_busy", "origin_room")


async def test_a_fire_holder_using_a_room_alias_blocks_a_wake_write(scenario):
    with_alias(scenario)
    await intention(scenario, SUBJECT, origin_room=ORIGIN)
    room_slots = slots(scenario)
    admitter = service(scenario, room_slots)
    job = _pending_job(conversation_id=ALIAS, requester_person_id=PERSON)
    access = IdentityAccess.for_files(persons=scenario.persons, policy=scenario.policy)
    outcomes = []

    async def speak(occasion):
        assert occasion.conversation_id == ALIAS
        outcomes.append(await revise(admitter))
        return "sent"

    await _tell_about_lost_jobs(
        [job], speak, room_slots, Metrics(), scenario.policy, access,
    )

    assert outcomes == [Refusal("room_busy", "origin_room")]
    assert isinstance(await revise(admitter), Stored)


async def test_an_unresolved_intention_room_is_refused(scenario):
    await intention(scenario, SUBJECT, origin_room="signal:unknown-fixture-room")
    room_slots = slots(scenario)
    assert await revise(service(scenario, room_slots)) == Refusal("unresolved_room", "origin_room")


async def test_verify_ends_a_due_intention_on_the_first_tick_after_its_room_releases(scenario):
    with_alias(scenario)
    deadline = AT + timedelta(minutes=1)
    await intention(scenario, SUBJECT, origin_room=f"signal:{ALIAS}", deadline=deadline)
    await intention(scenario, "roomless-due", origin_room=None, deadline=deadline)
    room_slots = slots(scenario)
    room_slots.acquire(KEY)
    observe = graph_observe(
        scenario.engine, lambda: deadline, Metrics(),
        room_slots=WakeRoomSlots(scenario.policy, room_slots),
    )

    await observe.tick()

    rows = await _rows(scenario.engine, INTENTION)
    assert (rows[SUBJECT]["state"], rows[SUBJECT]["ending"]) == ("open", None)
    assert rows["roomless-due"]["ending"] == "unknown"

    await room_slots.release_and_dispatch(KEY)
    await observe.tick()

    row = (await _rows(scenario.engine, INTENTION))[SUBJECT]
    assert (row["state"], row["ending"], row["ended_at"]) == ("ended", "unknown", deadline)


async def test_verify_defers_a_drop_when_the_room_becomes_busy_at_the_row_lock(scenario):
    deadline = AT + timedelta(minutes=1)
    for id_, origin in ((SUBJECT, ORIGIN), ("roomless-drop", None)):
        await intention(
            scenario, id_, origin_room=origin, drop_when_form="deadline",
            drop_when={"at": deadline.isoformat()},
        )
    holds = SqlRoomHolds(scenario.engine)
    room_slots = ConversationSlots(
        maxlen=3, spawn=asyncio.create_task, policy=scenario.policy, holds=holds)
    observe = graph_observe(
        scenario.engine, lambda: deadline, Metrics(),
        room_slots=WakeRoomSlots(scenario.policy, room_slots),
    )

    def held_after_lock(conn, cursor, statement, parameters, context, executemany):
        # A peer takes the room on the ending's own connection, so only a check that reads
        # through that transaction can see it.
        if (statement.startswith("SELECT intention.id \nFROM intention ")
                and "FOR UPDATE SKIP LOCKED" in statement and SUBJECT in parameters):
            conn.connection.cursor().execute(
                "INSERT INTO room_hold VALUES ($1, 'peer', now() + interval '60 s')", (ORIGIN,))

    engine = scenario.engine.sync_engine
    sa.event.listen(engine, "after_cursor_execute", held_after_lock)
    try:
        await observe.tick()
    finally:
        sa.event.remove(engine, "after_cursor_execute", held_after_lock)

    assert await room_slots.taken(KEY)
    rows = await _rows(scenario.engine, INTENTION)
    row = rows[SUBJECT]
    assert rows["roomless-drop"]["ending"] == "dropped"
    assert (row["state"], row["ending"]) == ("open", None)

    await holds.release(ORIGIN, "peer")
    await observe.tick()
    row = (await _rows(scenario.engine, INTENTION))[SUBJECT]
    assert (row["state"], row["ending"], row["ended_at"]) == ("ended", "dropped", deadline)


async def test_engagement_alias_acquisition_blocks_a_wake_write(scenario):
    with_alias(scenario)
    await intention(scenario, SUBJECT, origin_room=ORIGIN)
    room_slots = slots(scenario)
    admitter = service(scenario, room_slots)

    result = engagement.run(
        message=replace(MESSAGE, conversation_id=ALIAS),
        identity=PlatformIdentity("signal", "fixture-nora"),
        debounce=Debounce(0), slots=room_slots, metrics=Metrics(),
    )
    assert result is engagement.Admission.RUN_NOW
    assert await revise(admitter) == Refusal("room_busy", "origin_room")

    await room_slots.release_and_dispatch(KEY)
    assert isinstance(await revise(admitter), Stored)


@pytest.mark.parametrize("operation", ["drop", "close", "edge"])
async def test_all_intention_mutations_yield_to_the_held_origin_room(scenario, operation):
    await intention(scenario, SUBJECT, origin_room=ORIGIN)
    await scenario.item("generated-witness")
    room_slots = slots(scenario)
    room_slots.acquire(KEY)
    if operation == "edge":
        proposal = AddEdge(
            id="generated-edge", scope=Scope(WAKE.unit), basis="committed", type="cites",
            source=SUBJECT, target="generated-witness",
        )
    else:
        raw = {"op": operation, "base": SUBJECT}
        if operation == "close":
            raw["closing_evidence"] = "generated-witness"
        proposal = parse_intention_operation(raw, WAKE, zone=HONG_KONG)
        assert not isinstance(proposal, Refusal)
    result = await service(scenario, room_slots).admit(
        (proposal,), WAKE, (SUBJECT, "generated-witness"),
    )
    assert result.outcomes == (Refusal("room_busy", "origin_room"),)


async def test_an_inline_edge_cannot_write_from_a_held_intention(scenario):
    await intention(scenario, SUBJECT, origin_room=ORIGIN)
    room_slots = slots(scenario)
    room_slots.acquire(KEY)
    admitter = service(scenario, room_slots)
    created = parse_intention_operation(opening(), WAKE, zone=HONG_KONG)
    assert isinstance(created, CreateIntention)
    proposal = replace(created, links=(
        Link(type="serves", source=SUBJECT, target=created.id, basis="committed"),
    ))
    refused = await admitter.admit((proposal,), WAKE, (SUBJECT,))
    assert refused.outcomes == (Refusal("room_busy", "origin_room"),)
    await room_slots.release_and_dispatch(KEY)
    admitted = await admitter.admit((proposal,), WAKE, (SUBJECT,))
    assert isinstance(admitted.outcomes[0], Stored)


async def test_a_room_busy_wake_releases_without_counting(scenario):
    await stimulus(scenario, "generated")
    poller, (runner, metrics) = worker(scenario, {("generated",): WakeFailed("room_busy")})
    await tick(poller)
    [row] = await claim_rows(scenario)
    assert len(runner.seen) == 1
    assert (row["state"], row["attempts"]) == ("released", 0)
    assert metrics.get("nora_wake_stimulus_parked_total") == 0


def shared(scenario, kind=SqlRoomHolds):
    """One process's slots over its own store on the scenario's database."""
    return ConversationSlots(maxlen=3, spawn=asyncio.create_task, policy=scenario.policy,
                             holds=kind(scenario.engine))


async def test_reflection_and_the_verifier_see_a_room_another_process_holds(scenario):
    deadline = AT + timedelta(minutes=1)
    await intention(scenario, SUBJECT, origin_room=ORIGIN, deadline=deadline)
    speaking, reflecting = shared(scenario), shared(scenario)
    assert await speaking.try_acquire(KEY) is not None
    admitter = service(scenario, reflecting)
    observe = graph_observe(
        scenario.engine, lambda: deadline, Metrics(),
        room_slots=WakeRoomSlots(scenario.policy, reflecting),
    )
    assert not reflecting.held(KEY)  # nothing of this room is in the reflecting process

    assert await revise(admitter) == Refusal("room_busy", "origin_room")
    await observe.tick()
    assert (await _rows(scenario.engine, INTENTION))[SUBJECT]["state"] == "open"

    await speaking.release_and_dispatch(KEY)
    await observe.tick()
    assert (await _rows(scenario.engine, INTENTION))[SUBJECT]["ending"] == "unknown"


class _Unreadable(SqlRoomHolds):
    async def held(self, room):
        raise sa.exc.OperationalError("SELECT 1", {}, ConnectionResetError("gone"))


async def test_an_unreadable_slot_is_unavailable_to_reflection_and_skipped_by_the_verifier(
    scenario,
):
    deadline = AT + timedelta(minutes=1)
    await intention(scenario, SUBJECT, origin_room=ORIGIN, deadline=deadline)
    await intention(scenario, "roomless-due", origin_room=None, deadline=deadline)
    unreadable = shared(scenario, _Unreadable)
    observe = graph_observe(
        scenario.engine, lambda: deadline, Metrics(),
        room_slots=WakeRoomSlots(scenario.policy, unreadable),
    )
    outcome = await revise(service(scenario, unreadable))
    assert isinstance(outcome, Unavailable) and not outcome.commit_uncertain
    await observe.tick()
    rows = await _rows(scenario.engine, INTENTION)
    assert rows[SUBJECT]["state"] == "open"
    assert rows["roomless-due"]["ending"] == "unknown"  # positive control: the pass ran
