"""A portal room on real Postgres: its lines are its person's, wake in their own lane, are read
by a wake only as and while its holder is allowed `direct`, and reach the holder's member reads
alone, a merged identity's included. Generated placeholders."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.conversation.app.direct_transcript import DirectTranscriptReads
from nora.domain.api import ReadOutcome
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import PORTAL, room_key
from nora.domain.models import DeliveryStatus, NormalizedMessage, PersonRef
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
    serve_every_unit,
)
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.memory import WakeClaim, WakeClosed, WakeFailed, WakeGroup
from nora.memory.domain.threads import thread_address
from nora.persons import Persons
from nora.policy import Conversation, Policy
from tests.infra.test_direct_transcript import _Clock
from tests.infra.test_full_rooms import _bare_rooms
from tests.infra.test_graph_threads import A, B, _Graph, _reads
from tests.infra.test_pass_anchors import NOW
from tests.infra.test_retrieval_scope import AT, OTHER, OTHER_ROOM, PERSON, ROOM, UNIT, Scenario
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_claims import ORIGIN, stimulus
from tests.infra.test_wake_pass import tick, worker
from tests.infra.test_wake_runner import WakeModel, _block, runner

#: A former id of OTHER's, merged into them.
FORMER = "fixture-other-before"
MS = int(AT.timestamp() * 1000)


def _policy(*rooms: Conversation, direct: frozenset[str]) -> Policy:
    """The listed rooms of `rooms` in UNIT, the primary unit, where `direct` may talk with Nora."""
    return Policy(rooms, dm_persons=direct, _primary=UNIT,
                  _by_id={(r.platform, cid): r for r in rooms for cid in r.ids})


def _group_rooms(*people: str) -> tuple[Conversation, ...]:
    return tuple(
        Conversation("signal", frozenset({key}), frozenset(people), primary_id=key, unit=UNIT)
        for key in (ROOM, OTHER_ROOM)
    )


@pytest.fixture
async def scenario(clean_pg_url: str) -> AsyncIterator[Scenario]:
    """PERSON and OTHER share the unit's rooms; only OTHER may talk with Nora directly."""
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    people = {pid: PersonRef(pid, f"Fixture {pid}") for pid in (PERSON, OTHER)}
    persons = Persons(people, {}, _subject_aliases={FORMER: OTHER})
    try:
        yield Scenario(engine, persons, _policy(
            *_group_rooms(PERSON, OTHER), direct=frozenset({OTHER})))
    finally:
        await engine.dispose()


def _store(
    scenario: Scenario, persons: Persons | None = None, *, notices: bool = False,
) -> SqlRecordStore:
    persons = persons or scenario.persons
    access = IdentityAccess.for_files(persons, scenario.policy)
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, persons),
        RuntimeRevisions({}, scenario.policy, persons),
    )
    return SqlRecordStore(scenario.engine, registration=registration,
                          direct_owner=access.direct_owner, device_notices=notices)


async def _say(scenario: Scenario, holder: str, body: str, *, nora: bool = False,
               at_ms: int = MS, persons: Persons | None = None, notices: bool = False,
               raw: dict[str, Any] | None = None) -> int:
    said = NormalizedMessage(PORTAL, holder, "dm", "nora" if nora else holder, None, at_ms,
                             body, raw or {}, admitted_unit=UNIT)
    row = await _store(scenario, persons, notices=notices).append(
        message=said, is_nora=nora, person_id=None if nora else holder,
        delivery_status=DeliveryStatus.SENT)
    async with scenario.engine.begin() as conn:  # known when it was said
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == row).values(
            created_at=AT.isoformat()))
    return row


async def _graph_id(scenario: Scenario, row: int) -> str:
    async with scenario.engine.connect() as conn:
        return (await conn.execute(
            sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == row))).scalar_one()


# --- done when 3 -------------------------------------------------------------


async def test_a_portal_line_is_its_persons_with_its_graph_row_and_stimulus_in_its_full_room(
    scenario,
):
    said = await _say(scenario, OTHER, "Generated portal words")
    reply = await _say(scenario, OTHER, "Generated reply", nora=True, at_ms=MS + 1)

    async with scenario.engine.connect() as conn:
        rows = (await conn.execute(sa.select(
            MESSAGES.c.id, MESSAGES.c.direct_owner, MESSAGES.c.unit, MESSAGES.c.origin_room,
            MESSAGES.c.graph_id,
        ).order_by(MESSAGES.c.id))).all()
        stimuli = (await conn.execute(sa.select(
            GRAPH_STIMULUS.c.graph_id, GRAPH_STIMULUS.c.room, GRAPH_STIMULUS.c.unit,
        ))).all()
    full = room_key(PORTAL, OTHER)
    assert [row[:4] for row in rows] == [
        (said, OTHER, UNIT, full), (reply, OTHER, UNIT, full)]
    assert all(row.graph_id for row in rows)
    assert (await _graph_id(scenario, said), full, UNIT) in {tuple(s) for s in stimuli}
    assert {s.room for s in stimuli} == {full}
    assert await _bare_rooms(scenario.engine) == {}


# --- done when 4 -------------------------------------------------------------


async def test_a_portal_stimulus_is_claimed_in_its_own_lane(scenario):
    await stimulus(scenario, "portal-other", room=room_key(PORTAL, OTHER), age=9)
    await stimulus(scenario, "portal-person", room=room_key(PORTAL, PERSON), age=8)
    await stimulus(scenario, "group", room=ORIGIN, age=7)
    expected = (("portal-other",), ("portal-person",), ("group",))
    poller, (seen, _) = worker(scenario, {batch: WakeClosed() for batch in expected})

    for _ in expected:
        await tick(poller)

    assert {(claim.group.room, tuple(s.graph_id for s in claim.stimuli))
            for claim in seen.seen} == {
        (room_key(PORTAL, OTHER), ("portal-other",)),
        (room_key(PORTAL, PERSON), ("portal-person",)),
        (None, ("group",)),
    }


def _portal_claim(holder: str, graph_id: str) -> WakeClaim:
    room = room_key(PORTAL, holder)
    return WakeClaim(WakeGroup(UNIT, room), (GraphStimulus(
        UNIT, "new_item", graph_id, AT, "messages", room, holder),), NOW, "settled")


async def test_a_portal_wake_reads_as_its_holder_and_no_other_pass_sees_it(scenario):
    said = await _say(scenario, OTHER, "Generated portal words")
    await _say(scenario, PERSON, "Generated other portal words", at_ms=MS + 1)
    await scenario.item("group-line", "Generated group words", created_at=AT.isoformat(),
                        origin_room=ORIGIN)

    model = WakeModel([])
    assert await runner(scenario, model).run(
        _portal_claim(OTHER, await _graph_id(scenario, said))) == WakeClosed()
    transcript = _block(model.prompt(), "transcript")
    assert "Generated portal words" in transcript
    assert "Generated other portal words" not in model.prompt()
    assert "Generated group words" not in transcript

    group = WakeModel([])
    stimulus_ = GraphStimulus(UNIT, "new_item", "group-line", AT, "messages", ORIGIN, PERSON)
    assert await runner(scenario, group).run(
        WakeClaim(WakeGroup(UNIT, None), (stimulus_,), NOW, "settled")) == WakeClosed()
    assert "portal words" not in group.prompt()


async def test_no_wake_reads_the_portal_room_of_a_holder_without_direct(scenario):
    said = await _say(scenario, PERSON, "Generated portal words")
    model = WakeModel([])

    outcome = await runner(scenario, model).run(
        _portal_claim(PERSON, await _graph_id(scenario, said)))

    assert isinstance(outcome, WakeFailed) and not model.seen


# --- done when 6: the messages read ------------------------------------------


async def test_the_survivor_reads_what_a_former_ids_portal_room_holds(scenario):
    before = Persons({**scenario.persons.by_person, FORMER: PersonRef(FORMER, "Fixture before")},
                     {})
    await _say(scenario, FORMER, "Generated words before the merge", persons=before)
    reads = DirectTranscriptReads(
        access=IdentityAccess.for_files(scenario.persons, scenario.policy),
        primary_unit=lambda: UNIT, rows=SqlTranscriptHistory(scenario.engine),
        screen=lambda _text: None, clock=_Clock(), read_timeout=60,
    )

    read = await reads.list_messages(OTHER, room="portal")

    assert read.outcome is ReadOutcome.OK
    assert [m.text for m in read.payload.items] == ["Generated words before the merge"]


# --- done when 5 and 6: the member threads read ------------------------------


@pytest.fixture
async def threads(clean_pg_url: str) -> AsyncIterator[Scenario]:
    """A and B share the group room; each has a portal room; B's direct, the threads' A's."""
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    people = {pid: PersonRef(pid, pid) for pid in (A, B)}
    scenario = Scenario(engine, Persons(people, {}), _policy(
        *_group_rooms(A, B), direct=frozenset({A, B})))
    try:
        yield scenario
    finally:
        await engine.dispose()


async def _portal_thread(scenario: Scenario, holder: str, graph_id: str) -> str:
    """A line said in `holder`'s portal room and an errand begun there."""
    full = room_key(PORTAL, holder)
    await scenario.item(f"line:{graph_id}", "Generated portal line", room=holder, dm=True,
                        person=holder, origin_room=full)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(
            MESSAGES.c.graph_id == f"line:{graph_id}").values(platform=PORTAL))
    await intention(scenario, graph_id, origin_room=full, exposure="external",
                    owed_to=holder, identities=[holder])
    return thread_address(UNIT, graph_id)


async def _thread_ids(graph: _Graph, viewer: str) -> list[str]:
    read = await _reads(graph).list_threads(viewer, unit=UNIT)
    assert read.outcome is ReadOutcome.OK, read
    return [thread.id for thread in read.payload.items]


async def test_a_portal_thread_shows_to_its_holder_and_to_nobody_else(threads):
    errand = await _portal_thread(threads, A, "portal-errand")
    graph = _Graph(threads)

    assert await _thread_ids(graph, A) == [errand]
    assert await _thread_ids(graph, B) == []


async def test_the_survivor_reads_a_former_ids_portal_thread(threads):
    errand = await _portal_thread(threads, FORMER, "former-errand")
    graph = _Graph(threads)
    graph.bindings.aliases[FORMER] = A

    assert await _thread_ids(graph, A) == [errand]
    assert await _thread_ids(graph, B) == []
