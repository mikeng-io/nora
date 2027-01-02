"""Schedule and recheck deliveries with real PostgreSQL admission and act rows."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.ports import adapt
from nora.agent.toolkit.spec import _spec
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.models import PersonRef
from nora.domain.time_text import read_time
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import EDGE, ENTITY, INTENTION
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import (
    RegistrationScope,
    SqlItemRegistration,
    serve_every_unit,
)
from nora.memory import ActAuthority, act_pass
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.adapters.admission_rows import SqlAdmissionRows
from nora.memory.adapters.admission_store import SqlAdmissionStore
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.adapters.tools.intentions import _make_graph_commit, resolve_operation_handles
from nora.memory.app.admission import AdmissionService
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.acts import Act, ActIdentity, Outcome
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_ports import Stored
from nora.memory.domain.admission_proposals import CreateIntention, MergeEntities, Scope
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.memory.wire import admission, delivery_arbitration
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.subject import sandbox_as_of
from nora.testing.room_slots import FakeRoomSlots
from tests.builders import HONG_KONG
from tests.infra.test_act_envelope import _Revisions
from tests.infra.test_cognitive_graph_admission import (
    ACCOUNT,
    PASS,
    PERSON,
    _about,
    _authority,
    _rows,
    engine,  # noqa: F401
)
from tests.infra.test_graph_commit import _open
from tests.test_room_tools import _call

_RECIPIENT = PersonRef("second-recipient", "Generated Recipient")
_A = "signal:room-1"
_B = "signal:room-b"
_CONTEXT = replace(PASS, occasion="called")
_TRIGGER = {"kind": "time", "at": "Wed 2098-01-01T12:00:00Z", "zone": "UTC"}


def _policy(*, enabled=True, second_unit=PASS.unit):
    _, base, _ = _authority()
    people = frozenset({PERSON.person_id, _RECIPIENT.person_id})
    rooms = (
        *(replace(
            room, proactive=enabled,
            persons=people if room.primary_id == "room-1" else room.persons,
        ) for room in base.conversations),
        Conversation(
            "signal", frozenset({"room-b"}), people, primary_id="room-b",
            unit=second_unit, proactive=enabled,
        ),
    )
    return Policy(rooms, _by_id={(room.platform, room.primary_id): room for room in rooms})


def _people():
    return Persons(
        {person.person_id: person for person in (PERSON, _RECIPIENT)},
        {("signal", ACCOUNT): PERSON.person_id},
    )


def _tool(engine, graph=None):
    _, _, guard = _authority()
    policy, people = _policy(), _people()
    if graph is None:
        service = admission(
            engine, people, policy, guard, content_checks=False, room_slots=FakeRoomSlots({}),
            zone=HONG_KONG,
        )
    else:
        identity = AdmissionIdentity(people, policy)
        service = AdmissionService(
            SqlAdmissionStore(SqlAdmissionRows(engine, identity), graph, engine, zone=HONG_KONG),
            identity, guard, content_checks=False,
            room_slots=FakeRoomSlots({}), zone=HONG_KONG,
        )
    return _make_graph_commit(SimpleNamespace(intention_admission=service, metrics=Metrics()))


def _scheduled(*parents, **fields):
    return _open(
        **{"delivery": "choose_moment", "trigger": _TRIGGER, "serves": list(parents), **fields},
    )


async def _commit(tool, *operations, room=_A, shown=()):
    context = replace(_CONTEXT, room=room)
    with act_pass(
        ActAuthority(PASS.unit, pass_context=context), shown=frozenset(("item-1", *shown)),
    ):
        result = await tool(list(operations))
    return result["operations"]


async def _opened(tool, operation=None, **kwargs):
    entry, = await _commit(tool, operation or _open(), **kwargs)
    assert entry["status"] == "admitted", entry
    return entry["id"]


async def _drop(tool, graph_id):
    entry, = await _commit(tool, {"op": "drop", "base": graph_id}, shown=(graph_id,))
    assert entry["status"] == "admitted", entry


def _duplicate(entry, expected):
    assert (entry["status"], entry.get("reason"), entry.get("field")) == (
        "refused", "duplicate_delivery", expected,
    )


async def _act(engine, graph_id, verdict=None, *, destination=_A, fulfils=True):
    registration = SqlItemRegistration(RegistrationScope(_policy(), _people()), _Revisions())
    acts = SqlActStore(engine, registration)
    act = Act(
        ActIdentity("arbitration-fixture", graph_id, 0), "delivery", destination,
        ActAuthority(
            PASS.unit, PERSON.person_id, graph_id, destination, replace(PASS, pass_id=graph_id),
        ),
        "unknown", fulfils=fulfils,
    )
    assert await acts.reserve(act)
    if verdict is not None:
        await acts.observe(act, Outcome(verdict))


async def _recheck(engine, graph_id, destination=_A, *, policy=None):
    held = policy or _policy()
    arbiter = delivery_arbitration(engine, held, IdentityAccess.for_files(_people(), held))
    return await arbiter.recheck(graph_id, destination, datetime.now(UTC))


async def test_second_open_conflicts_and_its_sibling_is_admitted(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    first = await _opened(tool, _scheduled(parent), shown=(parent,))
    duplicate, sibling = await _commit(
        tool, _scheduled(parent, citations=[]), _open(), shown=(parent,),
    )
    _duplicate(duplicate, first)
    assert set(await _rows(engine, INTENTION)) == {parent, first, sibling["id"]}


@pytest.mark.parametrize("mode", ["live", "restored"])
@pytest.mark.parametrize("outcome", ["done", "uncertain", "unsent"])
async def test_intend_commit_applies_current_forget_to_matching_deliveries(
    engine, clean_pg_url, pg_template, mode, outcome,
):
    tool = _tool(engine)
    parent = await _opened(tool)
    sentinel = "Generated private scheduling condition"
    first = await _opened(tool, _scheduled(parent, content=sentinel), shown=(parent,))
    [control] = await _commit(tool, _scheduled(parent), shown=(parent,))
    _duplicate(control, first)
    due_at = read_time(_TRIGGER["at"], zone=HONG_KONG)
    await SqlGraphStimuli(engine).append(GraphStimulus(
        PASS.unit, "intention_due", first, due_at, "clock", occurrence=due_at.isoformat(),
    ))
    claims = SqlProactiveClaims(engine)
    [old_due] = await claims.due_intentions(due_at)
    assert (await _recheck(engine, first)).status == "deliver"
    if outcome != "unsent":
        await _act(engine, first, outcome)
    async with engine.connect() as conn:
        cut = await conn.scalar(sa.select(sa.func.clock_timestamp()))
    registration = SqlItemRegistration(RegistrationScope(_policy(), _people()), _Revisions())
    intake = SqlMemoryIntake(engine, registration, SqlCognitiveGraph(engine), zone=HONG_KONG)
    await intake.forget(unit=PASS.unit, author=PERSON.person_id, targets=(first,), at=cut)

    async def check(db):
        [result] = await _commit(_tool(db), _scheduled(parent), shown=(parent,))
        assert first not in str(result) and sentinel not in str(result), result
        if outcome == "unsent":
            assert result["status"] == "admitted", result
            assert result["id"] != first
        else:
            reason = "already_delivered" if outcome == "done" else "uncertain_prior"
            assert (result["status"], result["reason"]) == ("refused", reason), result
            assert not result.get("field") and "read the" not in result["note"].casefold(), result
        assert (await _recheck(db, first)).status == "withhold"
        queued = SqlProactiveClaims(db)
        assert not await queued.due_intentions(due_at)
        assert await queued.claim(old_due, due_at) is None

    if mode == "restored":
        async with sandbox_as_of(
            clean_pg_url,
            cut,
            revocation_authority_url=clean_pg_url,
            template=pg_template,
        ) as (url, _report):
            restored = serve_every_unit(create_sql_engine(url))
            try:
                await check(restored)
            finally:
                await restored.dispose()
    else:
        await check(engine)


class _ConcurrentGraph(SqlCognitiveGraph):
    def __init__(self, engine, barrier, joined, locked):
        super().__init__(engine)
        self._barrier = barrier
        self._joined = joined
        self._locked = locked

    async def write_admission(self, *args, after_write=None, **kwargs):
        async def coordinated(conn):
            await self._barrier.wait()
            self._joined.set()
            await after_write(conn)
            self._locked.append(await conn.scalar(sa.text(
                "SELECT EXISTS (SELECT 1 FROM pg_locks "
                "WHERE pid = pg_backend_pid() AND locktype = 'advisory' AND granted)"
            )))

        await super().write_admission(*args, after_write=coordinated, **kwargs)


async def test_two_connections_admit_one_delivery(engine, clean_pg_url):
    parent = await _opened(_tool(engine))
    other_engine = serve_every_unit(create_sql_engine(clean_pg_url))
    barrier, locked = asyncio.Barrier(2), []
    joined = asyncio.Event()

    async def compete(db, room):
        try:
            return await _commit(
                _tool(db, _ConcurrentGraph(db, barrier, joined, locked)),
                _scheduled(parent), room=room, shown=(parent,),
            )
        finally:
            if not joined.is_set():
                await barrier.abort()

    try:
        first, second = await asyncio.gather(
            compete(engine, _A), compete(other_engine, _B), return_exceptions=True,
        )
    finally:
        await other_engine.dispose()
    assert isinstance(first, list) and isinstance(second, list), (first, second)
    winner, loser = sorted([*first, *second], key=lambda entry: entry["status"])
    assert winner["status"] == "admitted"
    _duplicate(loser, winner["id"])
    assert locked == [True]
    assert set(await _rows(engine, INTENTION)) == {parent, winner["id"]}


async def test_different_owed_to_is_admitted(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    first = await _opened(tool, _scheduled(parent), shown=(parent,))
    second = await _opened(
        tool, _scheduled(parent, owed_to=_RECIPIENT.person_id), shown=(parent,),
    )
    rows = await _rows(engine, INTENTION)
    assert (rows[first]["owed_to"], rows[second]["owed_to"]) == (
        PERSON.person_id, _RECIPIENT.person_id,
    )


async def test_unresolved_open_is_admitted_without_scanning_prior_acts(engine):
    tool = _tool(engine)
    await SqlCognitiveGraph(engine).create(ENTITY, {
        "id": "entity:delivery-person", "unit": PASS.unit, "kind": "entity",
        "basis": "computed", "state": "admitted", "writer": "fixture", "exposure": "internal",
        "name": PERSON.name, "pointer_kind": "identity", "pointer_ref": PERSON.person_id,
    })
    first = await _opened(tool, _scheduled())

    def block_history_read(_conn, _cursor, statement, *_args):
        if "nora_act_outcome" in statement:
            raise sa.exc.OperationalError(None, None, ConnectionError("generated read failure"))

    sa.event.listen(engine.sync_engine, "before_cursor_execute", block_history_read)
    try:
        second = await _opened(tool, _scheduled(), room=_B)
    finally:
        sa.event.remove(engine.sync_engine, "before_cursor_execute", block_history_read)
    assert set(await _rows(engine, INTENTION)) == {first, second}
    assert {row["src_id"] for row in (await _rows(engine, EDGE)).values()
            if row["type"] == "about"} == {first, second}


async def test_done_blocks_its_room_until_the_parent_is_revised(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    original = await _opened(tool, _scheduled(parent), shown=(parent,))
    await _act(engine, original, "done")
    await _drop(tool, original)
    same, = await _commit(tool, _scheduled(parent), shown=(parent,))
    _duplicate(same, original)
    elsewhere = await _opened(tool, _scheduled(parent), room=_B, shown=(parent,))
    await _drop(tool, elsewhere)
    current = await _opened(tool, _open(op="revise", base=parent), shown=(parent,))
    latest = await _opened(tool, _scheduled(parent), shown=(parent,))
    rows = await _rows(engine, INTENTION)
    assert rows[current]["replaces"] == parent
    assert rows[latest]["origin_room"] == _A


async def test_revision_cannot_move_onto_another_deliveries_parent(engine):
    tool = _tool(engine)
    parent, other_parent = await _opened(tool), await _opened(tool)
    first = await _opened(tool, _scheduled(parent), shown=(parent,))
    base = await _opened(tool, _scheduled(other_parent), shown=(other_parent,))
    outcome, = await _commit(
        tool, _scheduled(parent, op="revise", base=base), shown=(parent, base),
    )
    _duplicate(outcome, first)
    assert (await _rows(engine, INTENTION))[base]["state"] == "open"


async def test_revision_into_choose_moment_is_arbitrated(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    first = await _opened(tool, _scheduled(parent), shown=(parent,))
    base = await _opened(tool, _open(serves=[parent]), shown=(parent,))
    outcome, = await _commit(
        tool, _scheduled(parent, op="revise", base=base), shown=(parent, base),
    )
    _duplicate(outcome, first)
    assert (await _rows(engine, INTENTION))[base]["delivery_mode"] == "when_it_comes_up"


async def test_firing_act_without_an_outcome_conflicts_across_destinations(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    first = await _opened(tool, _scheduled(parent), shown=(parent,))
    await _act(engine, first)
    await _drop(tool, first)
    outcome, = await _commit(tool, _scheduled(parent), room=_B, shown=(parent,))
    _duplicate(outcome, first)


async def test_revision_can_move_its_trigger_while_its_own_chain_is_firing(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    first = await _opened(tool, _scheduled(parent), shown=(parent,))
    await _act(engine, first)
    base = await _opened(tool, _scheduled(parent, op="revise", base=first), shown=(parent, first))
    replacement = await _opened(
        tool,
        _scheduled(parent, op="revise", base=base, trigger={
            **_TRIGGER, "at": "Sat 2098-02-01T00:00Z"}),
        shown=(parent, base),
    )
    assert (await _rows(engine, INTENTION))[replacement]["replaces"] == base


async def test_two_rooms_commit_together_or_roll_back_when_second_room_conflicts(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    already = await _opened(tool, _scheduled(parent), room=_B, shown=(parent,))
    await _act(engine, already, "done", destination=_B)
    await _drop(tool, already)
    existing = set(await _rows(engine, INTENTION))
    refused, = await _commit(tool, _scheduled(parent, rooms=[_A, _B]), shown=(parent,))
    _duplicate(refused, already)
    assert set(await _rows(engine, INTENTION)) == existing
    clean_parent = await _opened(tool)
    admitted, = await _commit(
        tool, _scheduled(clean_parent, rooms=[_A, _B]), shown=(clean_parent,),
    )
    assert admitted["status"] == "admitted", admitted
    rows = await _rows(engine, INTENTION)
    assert {rows[key]["origin_room"] for key in admitted["ids"]} == {_A, _B}


async def test_only_an_explicit_rooms_list_admits_a_shared_identity_for_two_rooms(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    first = await _opened(tool, _scheduled(parent), shown=(parent,))
    refused, = await _commit(tool, _scheduled(parent), room=_B, shown=(parent,))
    _duplicate(refused, first)
    await _drop(tool, first)
    wrapped = adapt(_spec("graph_commit", tool))
    with act_pass(
        ActAuthority(PASS.unit, pass_context=_CONTEXT), shown=frozenset((parent, "item-1")),
    ):
        result = await _call(wrapped, operations=[_scheduled(parent, rooms=[_A, _B])])
    entry, = result["operations"]
    assert entry["status"] == "admitted", entry
    rows = await _rows(engine, INTENTION)
    assert {rows[key]["origin_room"] for key in entry.get("ids", [])} == {_A, _B}


async def test_done_in_first_room_does_not_withhold_second_rooms_delivery(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    opened, = await _commit(tool, _scheduled(parent, rooms=[_A, _B]), shown=(parent,))
    assert opened["status"] == "admitted", opened
    first, second = opened["ids"]
    await _act(engine, first, "done")
    assert (await _recheck(engine, second, _B)).status == "deliver"


async def test_fresh_due_intention_can_deliver(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    scheduled = await _opened(tool, _scheduled(parent), shown=(parent,))
    assert (await _recheck(engine, scheduled)).status == "deliver"


async def test_superseded_revision_is_withheld(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    base = await _opened(tool, _scheduled(parent), shown=(parent,))
    current = await _opened(
        tool, _scheduled(parent, op="revise", base=base), shown=(base, parent),
    )
    assert (await _recheck(engine, current)).status == "deliver"
    assert (await _recheck(engine, base)).reason == "not_current"


@pytest.mark.parametrize(("verdict", "fulfils", "reason"), [
    ("done", True, "already_delivered"), ("uncertain", True, "uncertain_prior"),
    ("done", None, "uncertain_prior"),
])
async def test_recorded_prior_outcome_of_the_same_identity_withholds(
    engine, verdict, fulfils, reason,
):
    tool = _tool(engine)
    parent = await _opened(tool)
    previous = await _opened(tool, _scheduled(parent), shown=(parent,))
    await _drop(tool, previous)
    current = await _opened(tool, _scheduled(parent), shown=(parent,))
    assert (await _recheck(engine, current)).status == "deliver"
    await _act(engine, previous, verdict, fulfils=fulfils)
    result = await _recheck(engine, current)
    assert (result.status, result.reason) == ("withhold", reason)


async def test_recheck_withholds_when_room_loses_proactive_permission(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    scheduled = await _opened(tool, _scheduled(parent), shown=(parent,))
    result = await _recheck(engine, scheduled, policy=_policy(enabled=False))
    assert (result.status, result.reason) == ("withhold", "room_not_allowed")


async def test_recheck_withholds_when_the_destination_moves_to_another_unit(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    scheduled = await _opened(tool, _scheduled(parent), room=_B, shown=(parent,))
    assert (await _recheck(engine, scheduled, _B)).status == "deliver"
    moved = await _recheck(engine, scheduled, _B, policy=_policy(second_unit="affiliate"))
    assert (moved.status, moved.reason) == ("withhold", "not_current")


def _renamed():
    """The rooms after `room-1` was given a new id and kept its former one."""
    rooms = tuple(
        replace(room, primary_id="room-1-new", ids=room.ids | {"room-1-new"})
        if room.primary_id == "room-1" else room for room in _policy().conversations
    )
    return Policy(rooms, _by_id={(room.platform, key): room for room in rooms for key in room.ids})


@pytest.mark.parametrize(("stored", "expected"), [
    (_A, ("deliver", None)), (_B, ("withhold", "wrong_destination")),
])
async def test_only_a_reminder_stored_under_an_id_of_its_room_may_go_there(
    engine, stored, expected,
):
    tool = _tool(engine)
    parent = await _opened(tool)
    scheduled = await _opened(tool, _scheduled(parent), room=stored, shown=(parent,))
    result = await _recheck(engine, scheduled, "signal:room-1-new", policy=_renamed())
    assert (result.status, result.reason) == expected


async def test_a_delivery_made_under_the_rooms_former_id_is_not_said_again(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    previous = await _opened(tool, _scheduled(parent), shown=(parent,))
    await _drop(tool, previous)
    current = await _opened(tool, _scheduled(parent), shown=(parent,))
    await _act(engine, previous, "done")
    result = await _recheck(engine, current, "signal:room-1-new", policy=_renamed())
    assert (result.status, result.reason) == ("withhold", "already_delivered")


async def test_recheck_reports_a_failed_read_as_unavailable(engine):
    tool = _tool(engine)
    parent = await _opened(tool)
    scheduled = await _opened(tool, _scheduled(parent), shown=(parent,))

    def fail_read(_conn, _cursor, statement, *_args):
        if "nora_act_outcome" in statement:
            raise sa.exc.OperationalError(None, None, ConnectionError("generated read failure"))

    sa.event.listen(engine.sync_engine, "before_cursor_execute", fail_read)
    try:
        result = await _recheck(engine, scheduled)
    finally:
        sa.event.remove(engine.sync_engine, "before_cursor_execute", fail_read)
    assert (result.status, result.reason) == ("unavailable", "read_failed")


async def test_merged_entities_and_revised_parents_keep_one_live_subject(engine):
    _, policy, guard = _authority()
    service = admission(
        engine, _people(), policy, guard, content_checks=False,
        room_slots=FakeRoomSlots({(PASS.unit, _A): _A}), zone=HONG_KONG,
    )
    tool = _tool(engine)
    parent = await _opened(tool)
    new_parent = await _opened(tool, _open(op="revise", base=parent), shown=(parent,))
    entity, survivor = "entity:delivery-original", "entity:delivery-survivor"
    for key in (entity, survivor):
        await SqlCognitiveGraph(engine).create(ENTITY, {
            "id": key, "unit": PASS.unit, "kind": "entity", "basis": "inferred",
            "state": "admitted", "writer": "fixture", "exposure": "external", "name": key,
            "reasoning": "deduced", "confidence": "high",
        })
    old = parse_intention_operation(
        resolve_operation_handles(_scheduled(parent), HONG_KONG), PASS, zone=HONG_KONG)
    new = parse_intention_operation(
        resolve_operation_handles(_scheduled(new_parent), HONG_KONG), PASS, zone=HONG_KONG)
    assert isinstance(old, CreateIntention) and isinstance(new, CreateIntention)
    merge = MergeEntities(
        id="edge:delivery-merge", source=entity, survivor=survivor,
        scope=Scope(PASS.unit), basis="inferred", reasoning="deduced",
        confidence="high", citations=("item-1",),
    )
    first = replace(old, links=(*old.links, _about(old.id, entity)))
    second = replace(new, links=(*new.links, _about(new.id, survivor)))
    shown = ("item-1", parent, new_parent, entity, survivor)
    outcomes = (await service.admit((first, merge, second), PASS, shown)).outcomes
    assert outcomes == (
        Stored(first.id), Stored(merge.id, entity), Refusal("duplicate_delivery", first.id),
    )
