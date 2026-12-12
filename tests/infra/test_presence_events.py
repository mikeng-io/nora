"""Presence events: the fold's stay and trip boundaries as items that wake reflection."""

from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.whereis import Circle
from nora.app.wake_floor import WakePresenceReading, WakeRoomFloor
from nora.app.wake_poller import WakePoller
from nora.config import CognitionConfig
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import LiveRoom, room_key
from nora.domain.mobility import DWELL_CAP_MS
from nora.engagement.self_presence import PresenceReader
from nora.infra.life360 import PlacesRead, ReadStatus
from nora.infra.sql import create_sql_engine
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_STIMULUS_CLAIM,
    PRESENCE_EVENT,
    REGISTRY,
)
from nora.infra.sql.graph_replay_prepare import bootstrap_ready
from nora.infra.sql.graph_replay_schema import GRAPH_REPLAY_READY_INPUT
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.schema import MESSAGES, PRESENCE_STAYS, ROLLUP_COLOCATION
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.memory import WakeClosed, wire
from nora.memory.adapters.wake_claims import SqlWakeClaims
from nora.memory.domain.pass_inputs import PassScope, WakeInput
from nora.memory.domain.retrieval import ReadingRoom
from nora.memory.domain.wake import WakeGroup, WakePolicy
from nora.obs.metrics import Metrics
from nora.presence.collector import CircleSpec, PresenceCollector
from nora.testing.fakes import FakeRosterSource
from nora.testing.memory_index import FakeQueryEmbedder
from tests.infra.rollup_fixtures import RollupFixture
from tests.unit.test_presence_collector_synthetic import FakeLife360, member, ok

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
    """A healthy collector: a poll a minute, every member locatable from the first."""
    if silent:
        return
    for person in record.people:
        await _located(record, person, -40)
    for minute in range(-40, until_min):
        outcome = "error" if minute == failed_at else "ok"
        await record.health("presence", record.circle, "poll", outcome, _T0 + minute * _MIN)


async def _located(record, person, minute, state="live"):
    await PresenceStore(record.engine).record_member_state(
        circle_id=record.circle, person_id=person, state=state, at_ms=_T0 + minute * _MIN,
    )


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
    await _polls(record, failed_at=-10 if source == "failed_poll" else None,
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


@pytest.mark.parametrize("silence", ["sharing_off", "failed_poll_after_fifteen_minutes"])
async def test_a_departure_the_collector_did_not_see_raises_no_change(engine, silence):
    record = RollupFixture(engine)
    person = record.people[0]
    await _polls(record, failed_at=50 if silence != "sharing_off" else None)
    if silence == "sharing_off":
        await _located(record, person, 32, "sharing_off")
    await _run(record, -5)
    await _stay(record, person, 0, 30)
    await _run(record, 20)
    await _run(record, 70)
    events = await _events(record)
    ended = events[person, "stay_ended", _T0 + 30 * _MIN]
    # The stay closed on the clock: the proof runs from the last fix to that close.
    assert (ended["source_healthy"], ended["proof_from_ts"], ended["proof_to_ts"]) == (
        False, _T0 + 30 * _MIN, _T0 + 30 * _MIN + DWELL_CAP_MS,
    )
    assert [s.graph_id for s in await _changes(record)] == [
        events[person, "stay_began", _T0]["graph_id"],
    ]


@pytest.mark.parametrize("mode", ["managed", "file"])
async def test_a_member_a_restarted_collector_no_longer_sees_is_never_a_healthy_departure(
    engine, mode,
):
    record = RollupFixture(engine)
    person = record.people[0]
    await _polls(record)
    await _run(record, -5)
    await _stay(record, person, 0, 30)
    await _run(record, 20)
    # A new collector process: it remembers nobody, and its first read omits the person.
    spec = CircleSpec(record.circle, {} if mode == "managed" else {"m_person": person})
    collector = PresenceCollector(
        client=FakeLife360([ok(member("m_stranger", _T0))], [PlacesRead(ReadStatus.OK)]),
        store=PresenceStore(engine), circles=[spec], cadence_seconds=60,
    )
    await collector.collect_once(spec, now_ms=_T0 + 35 * _MIN)
    await _run(record, 70)
    ended = (await _events(record))[person, "stay_ended", _T0 + 30 * _MIN]
    assert ended["source_healthy"] is False
    assert [s.cues for s in await _changes(record)] == [("stay_began",)]


async def test_an_inadmissible_fix_never_shortens_a_departure_proof(engine):
    record = RollupFixture(engine)
    person = record.people[0]
    await _polls(record, failed_at=45)
    await _run(record, -5)
    await _stay(record, person, 0, 30)
    # The fold ignores a fix this inaccurate, so it cannot be what closed the stay.
    await record.fix(person, _T0 + 34 * _MIN, lat=_THERE[0], lng=_THERE[1], accuracy=500.0)
    await _run(record, 70)
    ended = (await _events(record))[person, "stay_ended", _T0 + 30 * _MIN]
    assert (ended["source_healthy"], ended["proof_to_ts"]) == (
        False, _T0 + 30 * _MIN + DWELL_CAP_MS,
    )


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
    access = IdentityAccess(file_persons=record.persons, file_policy=record.policy)
    coverage = await wire.replay_receipts(
        engine, access, LineagePolicy.from_policy(record.policy, access=access), record.policy,
    ).coverage(record.unit, arrival + timedelta(hours=2))
    # No past roster, circle or room setting is recorded: reported, never silently dropped.
    assert sorted(coverage.not_observable.values()) == ["audience_unreconstructable"] * len(queued)
    assert [item.source for item, _ in coverage.pending] == ["messages", "messages"]
    assert ready[0][0] == ready[-1][0] == "messages"
    assert ready[1] == ("presence_event", arrival)
    assert {source for source, _ in ready[1:-1]} == {"presence_event"}


class _NoDebrief:
    async def poll(self) -> None:
        return None


def _wake_poller(record, *, roster_lists_room, cooldown_seconds=0):
    platform, room = record.rooms[0]
    access = IdentityAccess(file_persons=record.persons, file_policy=record.policy)
    roster = FakeRosterSource(
        groups={room: (*(frozenset({p}) for p in record.people),)} if roster_lists_room else {},
    )

    def room_for(platform_, id_):
        return Room(platform=platform_, conversation_id=id_, roster_source=roster, access=access)

    floor = WakeRoomFloor(
        record.policy, access, room_for, SqlTranscriptHistory(record.engine),
        SqlRecordStore(record.engine),
        PresenceReader(policy=record.policy, adapters={}, rosters={platform: roster}), None,
        lambda _: None, display_name="Nora", record_chars=4000, prompt_window=20,
    )
    lineage = LineagePolicy.from_policy(
        record.policy, circles=(Circle(record.circle, frozenset(record.people)),), access=access,
    )
    runner = _Closes()
    metrics = Metrics()
    now = datetime.fromtimestamp((_T0 + 30 * _MIN) / 1000, UTC)
    poller = WakePoller(
        SqlWakeClaims(record.engine), runner, _NoDebrief(), record.policy, metrics,
        lambda: now, config=CognitionConfig(quiet_seconds=1, cooldown_seconds=cooldown_seconds),
        presence=WakePresenceReading(floor, lineage),
    )
    return poller, runner, metrics


class _Closes:
    def __init__(self) -> None:
        self.seen = []

    async def run(self, claimed):
        self.seen.append(claimed)
        return WakeClosed()


@pytest.mark.parametrize(("location", "roster"), [(True, True), (False, True), (True, False)])
async def test_a_presence_change_wakes_the_home_room_only_where_its_lineage_admits_it(
    engine, location, roster,
):
    record = await _together(engine, location=location)
    changes = {s.graph_id for s in await _changes(record)}
    poller, runner, metrics = _wake_poller(record, roster_lists_room=roster)
    await poller.poll()
    await poller.drain()
    async with engine.connect() as conn:
        claims = (await conn.execute(sa.select(
            GRAPH_STIMULUS_CLAIM.c.graph_id, GRAPH_STIMULUS_CLAIM.c.state,
            GRAPH_STIMULUS_CLAIM.c.pass_id,
        ))).all()
    if location and roster:
        [claim] = runner.seen
        assert {s.graph_id for s in claim.stimuli} == changes
        assert {(g, s) for g, s, _ in claims} == {(g, "closed") for g in changes}
        return
    # Closed before any pass runs, counted, and never a failed pass.
    assert runner.seen == []
    assert set(claims) == {(g, "closed", "no_reading_room") for g in changes}
    assert metrics.get("nora_errors_total", stage="wake_no_reading_room") == len(changes)


async def test_an_unread_presence_close_starts_no_cooldown_for_the_next_real_wake(engine):
    record = await _together(engine, location=False)
    poller, runner, _ = _wake_poller(record, roster_lists_room=True, cooldown_seconds=300)
    await poller.poll()
    await poller.drain()
    assert runner.seen == []
    now = datetime.fromtimestamp((_T0 + 30 * _MIN) / 1000, UTC)
    message = await record.message("signal", _T0 + 29 * _MIN, person=record.people[0])
    async with engine.connect() as conn:
        graph_id = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == message))
    async with engine.begin() as conn:
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            record.unit, "new_item", graph_id, now - timedelta(minutes=1), "messages",
        ))
    await poller.poll()
    await poller.drain()
    [claim] = runner.seen
    assert [s.graph_id for s in claim.stimuli] == [graph_id]
