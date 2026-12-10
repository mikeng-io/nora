"""Presence events: the fold's stay and trip boundaries as items that wake reflection."""

from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.whereis import Circle
from nora.domain.lineage import LiveRoom, room_key
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import EDGE, PRESENCE_EVENT, REGISTRY
from nora.infra.sql.graph_replay_prepare import bootstrap_ready
from nora.infra.sql.graph_replay_schema import GRAPH_REPLAY_READY_INPUT
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.schema import PRESENCE_STAYS, ROLLUP_COLOCATION
from nora.memory import wire
from nora.memory.adapters.wake_claims import SqlWakeClaims
from nora.memory.domain.pass_inputs import PassScope, WakeInput
from nora.memory.domain.retrieval import ReadingRoom
from nora.memory.domain.wake import WakeGroup, WakePolicy
from nora.testing.memory_index import FakeQueryEmbedder
from tests.infra.rollup_fixtures import RollupFixture

_T0 = 1_767_312_000_000
_MIN = 60_000
_HERE = (22.40, 114.10)
_THERE = (22.30, 114.20)
_SCOPE = ("unit", "identities", "excluded_identities", "exposure", "lineage")
_WAKE = WakePolicy(
    quiet_seconds=1, cue_quiet_seconds=1, batch_max=16, max_age_seconds=120,
    cooldown_seconds=0, max_concurrent_sessions=3, backoff_max_seconds=0,
)


@pytest.fixture
async def engine(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        yield engine
    finally:
        await engine.dispose()


async def _polls(record, *, until_min=180, failed_at=None, silent=False):
    if silent:
        return
    for minute in range(-2, until_min):
        outcome = "error" if minute == failed_at else "ok"
        await record.health("presence", record.circle, "poll", outcome, _T0 + minute * _MIN)


async def _stay(record, person, start_min, end_min, place=_HERE):
    for minute in range(start_min, end_min + 1, 2):
        await record.fix(person, _T0 + minute * _MIN, lat=place[0], lng=place[1])


async def _run(record, through_min):
    through = _T0 + through_min * _MIN
    build = await record.runner.ensure_build(through_ms=through)
    await record.runner.run(build_id=build, through_ms=through)


async def _changes(record):
    return tuple(
        s for s in await SqlGraphStimuli(record.engine).read(record.unit)
        if s.kind == "presence_change"
    )


async def _rows(record, table, *where):
    async with record.engine.connect() as conn:
        return (await conn.execute(sa.select(table).where(
            table.c.unit == record.unit, *where,
        ).order_by(table.c.id))).mappings().all()


async def _events(record):
    rows = await _rows(record, PRESENCE_EVENT)
    return {(r["subject_id"], r["event"], r["at_ts"]): r for r in rows}


async def test_a_stay_raises_one_change_at_each_end_scoped_like_it_and_a_recompute_none(engine):
    record = RollupFixture(engine)
    person = record.people[0]
    await _polls(record)
    await _run(record, -5)
    await _stay(record, person, 0, 30)
    await _run(record, 20)
    [arrival] = await _changes(record)
    assert arrival.eligible_at == datetime.fromtimestamp(_T0 / 1000, UTC)
    assert (arrival.room, arrival.identity) == (None, person)
    await _stay(record, person, 46, 90, _THERE)
    await _run(record, 70)
    events = await _events(record)
    began = events[person, "stay_began", _T0]
    ended = events[person, "stay_ended", _T0 + 30 * _MIN]
    assert {(s.graph_id, s.eligible_at) for s in await _changes(record)} >= {
        (began["graph_id"], began["occurred_at"]), (ended["graph_id"], ended["occurred_at"]),
    }
    assert sum(s.graph_id in {began["graph_id"], ended["graph_id"]}
               for s in await _changes(record)) == 2
    [stay] = await _rows(record, PRESENCE_STAYS, PRESENCE_STAYS.c.started_ts == _T0)
    for event in (began, ended):
        assert {k: event[k] for k in _SCOPE} == {k: stay[k] for k in _SCOPE}
    async with engine.connect() as conn:
        cited = set(await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == stay["graph_id"], EDGE.c.type == "cites",
        )))
        kinds = dict((await conn.execute(sa.select(REGISTRY.c.id, REGISTRY.c.kind).where(
            REGISTRY.c.id.in_([began["graph_id"], stay["graph_id"]]),
        ))).all())
    assert cited == {began["graph_id"], ended["graph_id"]}
    assert kinds == {began["graph_id"]: "item", stay["graph_id"]: "aggregate"}

    raised, recorded = await _changes(record), await _events(record)
    await _run(record, 70)
    await record.runner.rebuild(through_ms=_T0 + 70 * _MIN)
    assert await _changes(record) == raised
    assert (await _events(record)).keys() == recorded.keys()


@pytest.mark.parametrize("source", ["failed_poll", "silent"])
async def test_a_stale_presence_source_records_the_event_and_raises_no_change(engine, source):
    record = RollupFixture(engine)
    person = record.people[0]
    await _polls(record, failed_at=5 if source == "failed_poll" else None,
                 silent=source == "silent")
    await _run(record, -5)
    await _stay(record, person, 0, 30)
    await _run(record, 20)
    [event] = (await _events(record)).values()
    assert (event["event"], event["source_healthy"]) == ("stay_began", False)
    assert await _changes(record) == ()
    # The unproved event is known not to stimulate: neither a replay input nor unavailable.
    assert await bootstrap_ready(engine) == {record.unit: {}}
    assert await _ready(record) == []


async def _together(engine, *, location=False):
    record = RollupFixture(
        engine, people=("generated-ana", "generated-ben"), home=True, location=location,
    )
    await _polls(record)
    await _run(record, -5)
    for person in record.people:
        await _stay(record, person, 0, 40)
    await _run(record, 25)
    return record


async def test_a_colocation_raises_no_change_and_cites_the_arrivals_it_rests_on(engine):
    record = await _together(engine)
    arrivals = {e["graph_id"] for e in (await _events(record)).values()}
    assert {s.graph_id for s in await _changes(record)} == arrivals
    raised = await _changes(record)
    await _run(record, 35)
    [colocation] = await _rows(record, ROLLUP_COLOCATION, ROLLUP_COLOCATION.c.state == "live")
    async with engine.connect() as conn:
        cited = set(await conn.scalars(sa.select(EDGE.c.dst_id).where(
            EDGE.c.src_id == colocation["graph_id"], EDGE.c.type == "cites",
        )))
    assert cited == arrivals
    assert await _changes(record) == raised


async def test_a_presence_change_wakes_the_unit_pass_holding_the_event_and_colocation(engine):
    record = await _together(engine, location=True)
    [colocation] = await _rows(record, ROLLUP_COLOCATION, ROLLUP_COLOCATION.c.state == "live")
    platform, room = record.rooms[0]
    now = datetime.fromtimestamp((_T0 + 30 * _MIN) / 1000, UTC)
    claim = await SqlWakeClaims(engine).claim(
        WakeGroup(record.unit, None), room_key(platform, room), now, _WAKE,
    )
    assert claim is not None
    assert {s.kind for s in claim.stimuli} == {"presence_change"}
    access = IdentityAccess(file_persons=record.persons, file_policy=record.policy)
    lineage = LineagePolicy.from_policy(
        record.policy, circles=(Circle(record.circle, frozenset(record.people)),), access=access,
    )
    assembler = wire.pass_assembler(engine, access, lineage, FakeQueryEmbedder(), None)
    reading = ReadingRoom(platform, room, LiveRoom(frozenset(record.people)))
    context = await assembler.assemble(
        "wake", WakeInput(claim.stimuli), (), PassScope(reading, record.unit),
        now + timedelta(minutes=1),
    )
    # A bounded walk from the people may stop at a fan-out or depth limit: partial, not lost.
    assert context.status in ("ok", "partial"), context.cause
    assert {s.graph_id for s in claim.stimuli} | {colocation["graph_id"]} <= set(context.shown)


async def _ready(record):
    ready = GRAPH_REPLAY_READY_INPUT.c
    async with record.engine.connect() as conn:
        return (await conn.execute(sa.select(ready.source, ready.event_time).where(
            ready.unit == record.unit,
        ).order_by(ready.event_time, ready.graph_id))).all()


async def test_a_rebuild_makes_each_arrival_a_replay_input_in_source_order_with_items(engine):
    record = RollupFixture(engine, home=True)
    person = record.people[0]
    await _polls(record)
    await record.message("signal", _T0 - 10 * _MIN, person=person)
    await record.message("signal", _T0 + 30 * _MIN, person=person)
    await _stay(record, person, 0, 20)
    await record.runner.rebuild(through_ms=_T0 + 60 * _MIN)
    assert await _changes(record) == ()
    arrival = datetime.fromtimestamp(_T0 / 1000, UTC)
    queued = await _ready(record)
    assert queued[0] == ("presence_event", arrival)
    assert await bootstrap_ready(engine) == {record.unit: {}}
    ready = await _ready(record)
    assert [row for row in ready if row[0] == "presence_event"] == queued
    assert ready[0][0] == ready[-1][0] == "messages"
    assert ready[1] == ("presence_event", arrival)
    assert {source for source, _ in ready[1:-1]} == {"presence_event"}
