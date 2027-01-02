"""Presence events: the fold's stay and trip boundaries as items that wake reflection."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.agent.whereis import Circle
from nora.app.wake_poller import WakePoller
from nora.config import CognitionConfig
from nora.domain.lineage import LiveRoom
from nora.domain.rollup import EventPosition
from nora.infra.life360 import PlacesRead, ReadStatus
from nora.infra.sql import create_sql_engine
from nora.infra.sql.aggregate_crossings import SqlAggregateCrossings
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    GRAPH_STIMULUS,
    PRESENCE_EVENT,
    REGISTRY,
)
from nora.infra.sql.graph_replay_prepare import bootstrap_ready
from nora.infra.sql.graph_replay_schema import GRAPH_REPLAY_READY_INPUT
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import serve_every_unit
from nora.infra.sql.mobility import SqlMobilityStore
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.presence_events import cite_episode_events, write_citations
from nora.infra.sql.schema import (
    PRESENCE_STAYS,
    ROLLUP_BUILD,
    ROLLUP_COLOCATION,
    ROLLUP_FOLD_STATE,
)
from nora.memory import WakeClosed, wire
from nora.memory.domain.pass_inputs import PassScope, WakeInput
from nora.memory.domain.retrieval import ReadingRoom
from nora.memory.domain.wake import WakeGroup, WakePolicy
from nora.obs.metrics import Metrics
from nora.presence.collector import CircleSpec, PresenceCollector
from nora.subject.window_presence import mark_presence_events
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.builders import HONG_KONG
from tests.infra.rollup_fixtures import RollupFixture
from tests.unit.test_presence_collector_synthetic import FakeLife360, member, ok

_T0 = 1_767_312_000_000
_MIN = 60_000
_HERE = (22.40, 114.10)
_THERE = (22.30, 114.20)
_SCOPE = ("unit", "identities", "exposure", "lineage")
_WAKE = WakePolicy(
    quiet_seconds=1, cue_quiet_seconds=1, batch_max=16, max_age_seconds=120,
    cooldown_seconds=0, max_concurrent_sessions=3, backoff_max_seconds=0, zone=UTC,
)


@pytest.fixture
async def engine(clean_pg_url):
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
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
    assert stay["exposure"] == "location"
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


@pytest.mark.parametrize("fault", ["sharing_off", "failed_poll"])
async def test_a_departure_the_collector_did_not_see_raises_no_change(engine, fault):
    record = RollupFixture(engine)
    person = record.people[0]
    await _polls(record, failed_at=45 if fault == "failed_poll" else None)
    if fault == "sharing_off":
        await _located(record, person, 32, "sharing_off")
        await _located(record, person, 49)
    await _run(record, -5)
    await _stay(record, person, 0, 30)
    await _run(record, 20)
    await _stay(record, person, 50, 52, _THERE)
    await _run(record, 55)
    events = await _events(record)
    ended = events[person, "stay_ended", _T0 + 30 * _MIN]
    # They left at some time between the last fix here and the next one, elsewhere.
    assert (ended["source_healthy"], ended["proof_from_ts"], ended["proof_to_ts"]) == (
        False, _T0 + 30 * _MIN, _T0 + 50 * _MIN,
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
    await _stay(record, person, 50, 52, _THERE)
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
    # The fold ignores a fix this inaccurate, so it cannot be what ended the stay.
    await record.fix(person, _T0 + 34 * _MIN, lat=_THERE[0], lng=_THERE[1], accuracy=500.0)
    await _stay(record, person, 50, 52, _THERE)
    await _run(record, 70)
    ended = (await _events(record))[person, "stay_ended", _T0 + 30 * _MIN]
    assert (ended["source_healthy"], ended["proof_to_ts"]) == (
        False, _T0 + 50 * _MIN,
    )


async def test_a_persons_fixes_are_found_without_reading_the_persons_history(engine):
    record = RollupFixture(engine)
    person = record.people[0]
    await _polls(record)
    await _stay(record, person, 0, 30)
    await _stay(record, person, 46, 90, _THERE)
    sent = {}

    def capture(_conn, _cursor, statement, parameters, *_):
        for read, index in {
            "SELECT max(presence_fixes.ts)": "idx_presence_person_ts",
            "SELECT min(presence_fixes.ts)": "idx_presence_person_ts",
            "SELECT presence_fixes.id, presence_fixes.ts": "idx_presence_person_recorded",
        }.items():
            if statement.startswith(read):
                sent[read] = statement, parameters, index

    listener = (engine.sync_engine, "before_cursor_execute", capture)
    sa.event.listen(*listener)
    try:
        await _run(record, 100)
    finally:
        sa.event.remove(*listener)
    assert len(sent) == 3
    async with engine.connect() as conn:
        # A table this small is read whole; the plans must be the ones a large table gets.
        await conn.exec_driver_sql("SET enable_seqscan = off")
        await conn.exec_driver_sql("SET enable_bitmapscan = off")
        for statement, parameters, index in sent.values():
            plan = "\n".join((await conn.exec_driver_sql(
                f"EXPLAIN {statement}", parameters)).scalars())
            assert index in plan and "Sort" not in plan, plan


async def test_a_rebuild_cites_more_events_than_one_statement_can_bind(engine):
    record = RollupFixture(engine)
    await _polls(record)
    await _stay(record, record.people[0], 0, 30)
    await _stay(record, record.people[0], 46, 90, _THERE)
    await _run(record, 100)
    stay = (await _rows(record, PRESENCE_STAYS))[0]
    # Postgres takes 32,767 parameters in one statement, and an edge has 15.
    items = [f"event-{n}" for n in range(2500)]
    async with engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": item, "unit": record.unit, "kind": "item"} for item in items
        ])
        for _ in range(2):
            await write_citations(
                conn, [(stay, item) for item in items], table=PRESENCE_STAYS, writer="test",
            )
    cited = await _rows(record, EDGE, EDGE.c.writer == "test")
    assert sorted(edge["dst_id"] for edge in cited) == sorted(items)
    assert {edge["src_id"] for edge in cited} == {stay["graph_id"]}


async def _long_history(engine):
    """Two registered stays, and more starts than one statement can bind that name the first."""
    record = RollupFixture(engine)
    await _polls(record)
    await _stay(record, record.people[0], 0, 30)
    await _stay(record, record.people[0], 46, 90, _THERE)
    await _run(record, 100)
    build = (await record.store.current_build()).id
    return record, build, [_T0, *range(1, 33_000)]


async def test_a_long_history_cites_its_events_in_one_statement(engine):
    record, build, starts = await _long_history(engine)
    [stay] = await _rows(record, PRESENCE_STAYS, PRESENCE_STAYS.c.started_ts == _T0)
    cited = (EDGE.c.src_id == stay["graph_id"], EDGE.c.type == "cites")
    before = {edge["dst_id"] for edge in await _rows(record, EDGE, *cited)}
    async with engine.begin() as conn:
        await conn.execute(sa.delete(EDGE).where(*cited))
        await cite_episode_events(
            conn, PRESENCE_STAYS, build=build, subject=record.people[0], starts=starts)
    assert {edge["dst_id"] for edge in await _rows(record, EDGE, *cited)} == before
    assert len(before) == 2


async def test_a_long_history_is_linked_to_its_place_in_one_statement(engine):
    record, build, starts = await _long_history(engine)
    person = record.people[0]
    [(_, store)] = await record.mobility.scoped(build).for_each_unit(subject_id=person)
    place = await store.save_place(
        subject_id=person, circle_id=record.circle, place_id=None, lat=_HERE[0], lng=_HERE[1],
        radius_m=50.0, kind="home", confidence=0.8, label=None, saved_place_id=None,
        first_seen_ts=_T0, last_seen_ts=_T0 + 30 * _MIN,
    )
    await store.relink_stays(subject_id=person, links=dict.fromkeys(starts, place))
    linked = await _rows(record, PRESENCE_STAYS, PRESENCE_STAYS.c.place_id.is_not(None))
    assert [stay["started_ts"] for stay in linked] == [_T0]


async def test_a_long_history_publishes_its_unusual_stays(engine):
    record, build, starts = await _long_history(engine)
    first = next(s for s in await record.mobility.stays_for_subject(subject_id=record.people[0])
                 if s.started_ts == _T0)
    crossed = [first, *(replace(first, started_ts=at) for at in starts[1:9_000])]
    await SqlAggregateCrossings(engine).publish_crossings(
        build, ((record.unit, stay) for stay in crossed))
    [stay] = await _rows(record, PRESENCE_STAYS, PRESENCE_STAYS.c.started_ts == _T0)
    assert [s.graph_id for s in await SqlGraphStimuli(engine).read(record.unit)
            if s.kind == "aggregate_crossing"] == [stay["graph_id"]]


async def test_a_page_of_a_person_with_two_ids_reads_no_more_than_the_page(engine):
    sent = []

    def capture(_conn, _cursor, statement, parameters, *_):
        if statement.startswith("SELECT presence_fixes.id, presence_fixes.ts"):
            sent.append((statement, parameters))

    sa.event.listen(engine.sync_engine, "before_cursor_execute", capture)
    await SqlMobilityStore(engine, tz_name=HONG_KONG.key).fixes_since(
        person_ids=["generated-former", "generated-person"], after=EventPosition(0, 0),
        through_ms=_T0, limit=50,
    )
    sa.event.remove(engine.sync_engine, "before_cursor_execute", capture)
    assert sent
    async with engine.connect() as conn:
        # A table this small is read whole; the plans must be the ones a large table gets.
        await conn.exec_driver_sql("SET enable_seqscan = off")
        await conn.exec_driver_sql("SET enable_bitmapscan = off")
        for statement, parameters in sent:
            plan = "\n".join((await conn.exec_driver_sql(
                f"EXPLAIN {statement}", parameters)).scalars())
            assert "idx_presence_person_recorded" in plan and "Sort" not in plan, plan


async def test_a_silent_phone_raises_no_change_however_long_the_collector_polls(engine):
    record = RollupFixture(engine)
    person = record.people[0]
    await _polls(record)
    await _run(record, -5)
    await _stay(record, person, 0, 30)
    for minute in (20, 70, 175):
        await _run(record, minute)
    assert [event for _, event, _ in await _events(record)] == ["stay_began"]
    assert [s.cues for s in await _changes(record)] == [("stay_began",)]


async def test_a_tick_during_a_stay_does_not_prove_its_arrival_again(engine):
    record = RollupFixture(engine)
    person = record.people[0]
    await _polls(record)
    await _run(record, -5)
    await _stay(record, person, 0, 30)
    await _run(record, 20)
    read = []
    sa.event.listen(
        engine.sync_engine, "before_cursor_execute", lambda *args: read.append(args[2]))
    await _run(record, 25)
    assert any("presence_event" in statement for statement in read)
    assert not any("presence_member_state" in statement for statement in read)


async def test_an_unchanged_sharing_state_locks_and_writes_nothing(engine):
    """Nearly every poll finds the state it left; a row lock alone would reach the disk."""
    record = RollupFixture(engine)
    person = record.people[0]
    await _located(record, person, 0)
    asked: list[str] = []
    sa.event.listen(engine.sync_engine, "before_cursor_execute",
                    lambda *args: asked.append(args[2]))
    await _located(record, person, 1)
    assert asked and not any("FOR UPDATE" in s or s.startswith("INSERT") for s in asked)
    await _located(record, person, 2, state="unavailable")
    assert any(s.startswith("INSERT INTO presence_member_state") for s in asked)


async def _travels(record) -> list[int]:
    """Two drives between three rests; return the minute of every fix."""
    person = record.people[0]
    back = 74 + 13 * 60
    way = [(m, (_HERE[0] - (m - 41) * 0.01, _HERE[1] + (m - 41) * 0.01)) for m in range(42, 51)]
    # The first positions scatter: ten minutes in, they fit no circle, and at 12 they do.
    scatter = {0: 0.0010, 5: -0.0004, 8: -0.0004, 9: -0.0004, 10: 0.0004, 12: 0.0004}
    # One stray position at 32, and thirteen hours of silence after the second drive.
    track = [
        *((m, (_HERE[0] + off, _HERE[1])) for m, off in scatter.items()),
        *((m, _HERE) for m in range(15, 31, 5)), (32, _THERE), (35, _HERE), (40, _HERE), *way,
        *((m, _THERE) for m in range(51, 67, 5)),
        *((m, (_THERE[0] - (m - 67) * 0.01, _THERE[1])) for m in range(68, 75)),
        *((m, _HERE) for m in range(back, back + 16, 5)),
    ]
    await _located(record, person, -40)
    for minute in (*range(-40, 80), *range(80, back + 20, 10)):
        await record.health("presence", record.circle, "poll", "ok", _T0 + minute * _MIN)
    for minute, (lat, lng) in track:
        await record.fix(person, _T0 + minute * _MIN, lat=lat, lng=lng)
    return [minute for minute, _ in track]


async def test_a_window_replay_finds_each_boundary_at_the_fix_that_showed_it_live(engine):
    record = RollupFixture(engine)
    minutes = [-5, *await _travels(record)]
    back = minutes[-4]
    seen: dict[str, int] = {}
    for minute in minutes:
        await _run(record, minute)
        for stimulus in await _changes(record):
            seen.setdefault(stimulus.graph_id, minute)
    names = {r["graph_id"]: (r["event"], (r["at_ts"] - _T0) // _MIN) for r in (
        await _events(record)
    ).values()}
    # Nothing across the thirteen hours is proved, and a drive first known to have begun
    # after them is no news.
    assert {names[graph_id]: minute for graph_id, minute in seen.items()} == {
        ("stay_began", 0): 12, ("stay_ended", 40): 43,
        ("trip_began", 42): 61, ("trip_ended", 50): 61, ("stay_began", 51): 61,
        ("stay_ended", 66): 69,
    }
    assert set(names.values()) - {names[graph_id] for graph_id in seen} == {
        ("trip_began", 68), ("trip_ended", 74), ("stay_began", back),
    }

    # It is an input for a history replay all the same, as a rebuild would make it.
    assert len(await _ready(record)) == len(seen) + 1

    async with engine.begin() as conn:
        await conn.execute(sa.delete(GRAPH_STIMULUS))
        await conn.execute(sa.text(
            "UPDATE presence_member_state SET recorded_at = to_timestamp(at_ms / 1000.0)",
        ))
    replayed: dict[str, int] = {}
    for since, until in pairwise(minutes):
        async with engine.begin() as conn:
            await mark_presence_events(
                conn, record.registration, unit=record.unit, members=record.people,
                since_ms=_T0 + since * _MIN, until_ms=_T0 + until * _MIN,
                gap_ms=900_000, radius_m=120, min_dwell_ms=600_000,
            )
        for stimulus in await _changes(record):
            replayed.setdefault(stimulus.graph_id, until)
    assert replayed == seen


async def test_a_window_replay_finds_the_first_departure_of_somebody_beside_an_older_one(engine):
    record = RollupFixture(engine, people=("generated-ana", "generated-ben"))
    ana, ben = record.people
    await _polls(record)
    for start, place in ((0, _HERE), (40, _THERE), (80, _HERE), (120, _THERE)):
        await _stay(record, ana, start, start + 20, place)
    await _stay(record, ben, 0, 30)
    await _stay(record, ben, 160, 162, _THERE)
    await record.runner.rebuild(through_ms=_T0 + 175 * _MIN)
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE presence_member_state SET recorded_at = to_timestamp(at_ms / 1000.0)",
        ))
        await mark_presence_events(
            conn, record.registration, unit=record.unit, members=record.people,
            since_ms=_T0 + 161 * _MIN, until_ms=_T0 + 175 * _MIN,
            gap_ms=900_000, radius_m=120, min_dwell_ms=600_000,
        )
    assert [(s.identity, s.cues) for s in await _changes(record)] == [(ben, ("stay_ended",))]


async def test_a_build_folded_fix_by_fix_says_what_a_rebuild_says(engine):
    record = RollupFixture(engine)
    person = record.people[0]

    async def episodes():
        stays = await record.mobility.stays_for_subject(subject_id=person)
        trips = await record.mobility.trips_for_subject(subject_id=person)
        [fold] = await _fold_rows(record)
        return (
            [replace(stay, place_id=None) for stay in stays],
            [replace(trip, corridor_id=None) for trip in trips], fold,
        )

    for minute in await _travels(record):
        await _run(record, minute)
    ticked = await episodes()
    await record.runner.rebuild(through_ms=_T0 + minute * _MIN)
    assert (len(ticked[0]), len(ticked[1])) == (2, 2)
    assert await episodes() == ticked


async def _fold_rows(record):
    fold = ROLLUP_FOLD_STATE.c
    async with record.engine.connect() as conn:
        return (await conn.execute(sa.select(
            fold.open_stay, fold.window_fix_ids, fold.frontier_ts, fold.late_fixes,
        ).join(ROLLUP_BUILD, ROLLUP_BUILD.c.id == fold.build_id).where(
            ROLLUP_BUILD.c.status == "current",
        ))).all()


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
    access = IdentityAccess(file_persons=record.persons, file_policy=record.policy)
    lineage = LineagePolicy.from_policy(
        record.policy, circles=(Circle(record.circle, frozenset(record.people)),), access=access,
    )
    claims = wire.wake_claims(engine, access, lineage)
    claim = await claims.claim(WakeGroup(record.unit, None), now, _WAKE)
    assert claim is not None
    assert {s.kind for s in claim.stimuli} == {"presence_change"}
    assembler = wire.pass_assembler(engine, access, lineage, FakeQueryEmbedder(), None,
                                    zone=HONG_KONG)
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
        engine, access, LineagePolicy.from_policy(record.policy, access=access), zone=HONG_KONG,
    ).coverage(record.unit, arrival + timedelta(hours=2))
    assert not coverage.not_observable
    assert [item.source for item, _ in coverage.pending] == [source for source, _ in ready]
    assert ready[0][0] == ready[-1][0] == "messages"
    assert ready[1] == ("presence_event", arrival)
    assert {source for source, _ in ready[1:-1]} == {"presence_event"}


def _wake_poller(record):
    access = IdentityAccess.for_files(record.persons, record.policy)
    lineage = LineagePolicy.from_policy(record.policy, access=access)
    runner = _Closes()
    now = datetime.fromtimestamp((_T0 + 30 * _MIN) / 1000, UTC)
    poller = WakePoller(
        wire.wake_claims(record.engine, access, lineage), runner, Metrics(),
        lambda: now, config=CognitionConfig(quiet_seconds=1, batch_min=1),
    )
    return poller, runner


class _Closes:
    def __init__(self) -> None:
        self.seen = []

    async def run(self, claimed):
        self.seen.append(claimed)
        return WakeClosed()


async def test_location_off_does_not_remove_a_unit_presence_stimulus(engine):
    record = await _together(engine, location=False)
    changes = {s.graph_id for s in await _changes(record)}
    poller, runner = _wake_poller(record)
    await poller.poll()
    await poller.drain()
    [claim] = runner.seen
    assert {s.graph_id for s in claim.stimuli} == changes
