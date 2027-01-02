"""Compare every live aggregate column and its registry row across rebuilds.

Excluded: surrogate ids and DB-stamped timestamps; foreign surrogate ids compare through their
semantic ids. A saved-place head compares live places only; earlier tombstones are history."""

import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from nora.analytics.runner import CODE_VERSION
from nora.domain.observations import Observation, PollPayload, SourceScope
from nora.domain.presence import SavedPlace
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, GRAPH_STIMULUS, INTENTION, REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.item_registration import epoch_ms
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.observations import SqlObservationStore
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.schema import (
    MESSAGES,
    METADATA,
    PRESENCE_CORRIDORS,
    PRESENCE_DERIVED_PLACES,
    PRESENCE_FIXES,
    PRESENCE_STAYS,
)
from nora.memory import ActAuthority, ActEnvelope, act_pass, record_pass_handoff_note, settle_pass
from nora.memory.adapters.act_store import SqlActStore, rebuild_deed
from nora.memory.adapters.lesson_tally import rebuild_lesson_tally
from nora.memory.domain.registration import AGGREGATE_FAMILIES
from nora.memory.wire import claim_support, intention_verifier
from nora.testing.room_slots import FakeRoomSlots
from tests.builders import HONG_KONG
from tests.conftest import _pg_database
from tests.infra.rollup_fixtures import RollupFixture
from tests.infra.test_cognitive_graph_admission import PASS
from tests.infra.test_condition_matcher import _intention
from tests.infra.test_digital_activity import GAME, World, observation
from tests.infra.test_support import _evidence

pytestmark = pytest.mark.asyncio(loop_scope="module")

_SYSTEM_COLUMNS = {
    "registry": {"registered_at", "tombstoned_at"},
    "presence_stays": {"id", "build_id", "asserted_at", "recorded_at"},
    "presence_trips": {"id", "build_id", "asserted_at", "recorded_at"},
    "presence_derived_places": {"id", "build_id", "asserted_at", "recorded_at"},
    "presence_occupancy": {"id", "build_id", "asserted_at", "recorded_at"},
    "presence_place_rhythm": {"build_id", "asserted_at", "recorded_at"},
    "presence_corridors": {"id", "build_id", "asserted_at", "recorded_at"},
    "rollup_colocation": {"id", "build_id", "asserted_at", "recorded_at"},
    "rollup_outing": {"id", "build_id", "asserted_at", "recorded_at"},
    "rollup_response": {"id", "build_id", "asserted_at", "recorded_at"},
    "rollup_tie": {"id", "build_id", "asserted_at", "recorded_at"},
    "rollup_daybook": {"id", "build_id", "asserted_at", "recorded_at"},
    "presence_places": set(),
    "platform_object_state": {"id", "asserted_at", "created_at", "updated_at"},
    "claim_support": set(),
    "intention_verdict": set(),
    "lesson_tally": {"asserted_at"},
    "graph_deed": set(),
    "graph_exchange": set(),
    "activity_session": {"id"},
    "rollup_coplay": {"id"},
}
_REFERENCE_COLUMNS = {
    "presence_stays": {"place_id": PRESENCE_DERIVED_PLACES},
    "presence_trips": {"corridor_id": PRESENCE_CORRIDORS},
    "presence_occupancy": {"place_id": PRESENCE_DERIVED_PLACES},
    "presence_place_rhythm": {"place_id": PRESENCE_DERIVED_PLACES},
}

_MIN = 60_000
_HOUR = 60 * _MIN
_DAY = 24 * _HOUR
_START = 1_767_225_600_000 - 8 * _HOUR
_WATERMARK = _START + 4 * _DAY
_PEOPLE = ("generated-a", "generated-b")
_HOMES = ((22.40, 114.1), (22.35, 114.2))
_PUB = (22.28, 114.15)


def _stamp(row):
    return json.dumps(row, sort_keys=True, default=str, ensure_ascii=False)


async def _snapshot(engine, table, *, build=None):
    filters = [table.c.state == "live"]
    if build is not None:
        filters.append(table.c.build_id == build)
    async with engine.connect() as conn:
        exclusions = _SYSTEM_COLUMNS[table.name]
        assert exclusions <= set(table.c.keys())
        sql = sa.select(table).where(*filters)
        rows = [dict(row) for row in (await conn.execute(sql)).mappings()]
        assert rows, f"{table.name} produced no live aggregate"
        for derived in rows:
            for name, target in _REFERENCE_COLUMNS.get(table.name, {}).items():
                if derived[name] is not None:
                    derived[name] = await conn.scalar(
                        sa.select(target.c.graph_id).where(
                            target.c.id == derived[name],
                        )
                    )
                    assert derived[name] is not None, (table.name, name)
        keys = {(row["graph_id"], row["unit"]) for row in rows}
        assert None not in {part for key in keys for part in key}, table.name
        assert len(keys) == len(rows), table.name
        refs = REGISTRY.c
        registry = (
            (
                await conn.execute(
                    sa.select(REGISTRY).where(
                        sa.tuple_(refs.id, refs.unit).in_(keys),
                    )
                )
            )
            .mappings()
            .all()
        )
    assert {(row["id"], row["unit"]) for row in registry} == keys
    assert all(row["kind"] == "aggregate" and row["state"] == "live" for row in registry)
    return (
        sorted(({k: v for k, v in row.items() if k not in exclusions} for row in rows), key=_stamp),
        sorted(
            ({k: v for k, v in row.items() if k not in _SYSTEM_COLUMNS["registry"]}
             for row in registry), key=_stamp,
        ),
    )


async def _rest(record, person, at, point, address):
    for i in range(7):
        await record.fix(person, at + i * 5 * _MIN, lat=point[0], lng=point[1], address=address)


async def _trip(record, person, at, origin, destination):
    for i in range(6):
        fraction = i / 5
        await record.fix(
            person,
            at + i * _MIN,
            lat=origin[0] + fraction * (destination[0] - origin[0]),
            lng=origin[1] + fraction * (destination[1] - origin[1]),
            address=f"Fixture road {i}",
            driving=True,
        )


async def _seed_rollup(record):
    store = PresenceStore(
        record.engine,
        registration=record.registration,
        aggregate_graph=SqlCognitiveGraph(record.engine),
    )
    await store.replace_places(
        circle_id=record.circle,
        observed_persons=_PEOPLE,
        places=[
            SavedPlace(record.circle, f"home-{i}", f"Home {i}", *point, _START, radius_m=80)
            for i, point in enumerate(_HOMES)
        ],
    )
    await record.health("signal", "", "transition", "up", _START - _MIN)
    for day in range(4):
        start = _START + day * _DAY
        for person, home in zip(_PEOPLE, _HOMES, strict=True):
            await _rest(record, person, start + _HOUR, home, f"{person} home")
            await _trip(record, person, start + 8 * _HOUR, home, _PUB)
            await _rest(record, person, start + 9 * _HOUR, _PUB, "Fixture pub")
            await _trip(record, person, start + 10 * _HOUR, _PUB, home)
            await _rest(record, person, start + 23 * _HOUR, home, f"{person} home")
        first = start + 11 * _HOUR
        await record.message("signal", first, person=_PEOPLE[0], body="Fixture conversation")
        await record.message("signal", first + _MIN, person=_PEOPLE[1], quoted_ts=first)
        sent = first + 2 * _MIN
        await record.message(
            "signal", sent, is_nora=1, body="Fixture question", delivery_status="sent"
        )
        await record.message("signal", sent + _MIN, person=_PEOPLE[0], quoted_ts=sent)
    expired = await record.message(
        "signal", _START + _HOUR, person=_PEOPLE[0], body="Generated retained endpoint",
    )
    async with record.engine.begin() as conn:
        (old,) = await tombstone_items(conn, MESSAGES, MESSAGES.c.id == expired)
        state = await conn.scalar(sa.select(REGISTRY.c.state).where(
            REGISTRY.c.unit == record.unit, REGISTRY.c.id == old["graph_id"],
        ))
        assert state == "tombstoned"
    await record.health("presence", record.circle, "poll", "ok", _WATERMARK)


@pytest.fixture(scope="module")
async def builds(pg_module_url):
    # One immutable record and three builds are shared by the read-only
    # interval/bucket cases within this module.
    engine = create_sql_engine(pg_module_url)
    record = RollupFixture(engine, people=_PEOPLE)
    try:
        await _seed_rollup(record)
        incremental = []
        for schedule in (
            (_START + 12 * _HOUR, _START + 2 * _DAY, _START + 3 * _DAY, _WATERMARK),
            (_START + _DAY + 11 * _HOUR, _START + 3 * _DAY + 5 * _HOUR, _WATERMARK),
        ):
            build = await record.store.create_build(
                code_version=CODE_VERSION, params_sha256=record.runner.params
            )
            for through in schedule:
                report = await record.runner.run(build_id=build, through_ms=through)
                assert report.failed == ()
            incremental.append(build)
        rebuilt = await record.runner.rebuild(through_ms=_WATERMARK, switch=False)
        yield engine, (*incremental, rebuilt)
    finally:
        await engine.dispose()


async def test_a_switch_retires_what_only_a_build_before_the_last_still_has(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    record = RollupFixture(engine, people=_PEOPLE[:1])
    try:
        await _rest(record, _PEOPLE[0], _START, _HOMES[0], "Fixture home")
        await _rest(record, _PEOPLE[0], _START + 2 * _HOUR, _PUB, "Fixture pub")
        oldest = await record.runner.rebuild(through_ms=_START + 3 * _HOUR)
        # A row of the oldest build that no later build has, as an earlier version left them.
        async with engine.begin() as conn:
            row = dict((await conn.execute(sa.select(PRESENCE_STAYS).where(
                PRESENCE_STAYS.c.build_id == oldest).limit(1))).mappings().one())
            row.pop("id")
            row |= {"graph_id": "generated-left-over", "started_ts": row["started_ts"] + 1}
            await conn.execute(sa.insert(REGISTRY).values(
                id=row["graph_id"], unit=record.unit, kind="aggregate"))
        await record.runner.rebuild(through_ms=_START + 3 * _HOUR)
        async with engine.begin() as conn:
            await conn.execute(sa.insert(PRESENCE_STAYS).values(row))
        current = await record.runner.rebuild(through_ms=_START + 3 * _HOUR)
        async with engine.connect() as conn:
            assert await conn.scalar(sa.select(REGISTRY.c.state).where(
                REGISTRY.c.id == row["graph_id"])) == "tombstoned"
            kept = (await conn.execute(sa.select(REGISTRY.c.state).join(
                PRESENCE_STAYS, PRESENCE_STAYS.c.graph_id == REGISTRY.c.id,
            ).where(PRESENCE_STAYS.c.build_id == current))).scalars().all()
        assert kept and set(kept) == {"live"}
    finally:
        await engine.dispose()


async def test_a_switch_leaves_a_build_that_is_still_computed_its_rows(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    record = RollupFixture(engine, people=_PEOPLE[:1])

    async def live(build):
        async with engine.connect() as conn:
            return await conn.scalar(sa.select(sa.func.count()).select_from(
                PRESENCE_STAYS.join(REGISTRY, REGISTRY.c.id == PRESENCE_STAYS.c.graph_id),
            ).where(PRESENCE_STAYS.c.build_id == build, PRESENCE_STAYS.c.state == "live",
                    REGISTRY.c.state == "live"))

    try:
        for i, spot in enumerate((_HOMES[0], _PUB, _HOMES[1], _PUB)):
            await _rest(record, _PEOPLE[0], _START + 2 * i * _HOUR, spot, f"Fixture {i}")
        await record.runner.rebuild(through_ms=_START + 3 * _HOUR)
        # The later one reads further, and is not switched in before the first is.
        first = await record.runner.rebuild(through_ms=_START + 3 * _HOUR, switch=False)
        later = await record.runner.rebuild(through_ms=_START + 9 * _HOUR, switch=False)
        computed = await live(later)
        assert computed > await live(first) > 0
        await record.store.switch_build(build_id=first)
        assert await live(later) == computed
        await record.store.switch_build(build_id=later)
        assert await live(later) == computed
    finally:
        await engine.dispose()


async def test_a_killed_rebuild_keeps_nothing_live_that_has_left_the_statistics(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    record = RollupFixture(engine, people=_PEOPLE[:1])
    try:
        for i, spot in enumerate((_HOMES[0], _PUB, _HOMES[1])):
            await _rest(record, _PEOPLE[0], _START + 2 * i * _HOUR, spot, f"Fixture {i}")
        through = _START + 5 * _HOUR
        await record.runner.rebuild(through_ms=through)
        # Killed before its switch, it stays marked as being computed.
        killed = await record.runner.rebuild(through_ms=through, switch=False)
        stay = PRESENCE_STAYS.c
        async with engine.begin() as conn:
            gone = await conn.scalar(sa.select(stay.graph_id).where(
                stay.build_id == killed, stay.started_ts == _START))
            assert gone is not None
            await conn.execute(sa.delete(PRESENCE_FIXES).where(
                PRESENCE_FIXES.c.ts < _START + _HOUR))
        current = await record.runner.rebuild(through_ms=through)
        async with engine.connect() as conn:
            kept = (await conn.execute(sa.select(stay.graph_id).where(
                stay.build_id == current))).scalars().all()
            assert kept and gone not in kept
            assert await conn.scalar(sa.select(REGISTRY.c.state).where(
                REGISTRY.c.id == gone)) == "tombstoned"
    finally:
        await engine.dispose()


async def _reset_head(engine, table):
    async with engine.begin() as conn:
        keys = (
            await conn.execute(sa.delete(table).returning(table.c.graph_id, table.c.unit))
        ).all()
        await conn.execute(
            sa.delete(REGISTRY).where(sa.tuple_(REGISTRY.c.id, REGISTRY.c.unit).in_(keys))
        )


async def _platform_heads(record, table):
    store = SqlObservationStore(record.engine, registration=record.registration)
    scope = SourceScope("signal", "generated-adapter", dict(record.rooms)["signal"])
    newest = None
    for i, state in enumerate(("open", "closed", "withdrawn"), start=1):
        obs = Observation(
            "poll",
            scope,
            "generated-poll",
            "create" if i == 1 else "revise",
            PollPayload(options=(("a", f"Fixture choice {i}"),), state=state),
            occurred_ms=_START + i * _MIN,
            received_ms=_START + i * _MIN,
            time_quality="upstream",
            actor_id=_PEOPLE[i % 2],
        )
        newest = await store.append(
            observation=obs, event_id=f"event-{i}", source_digest=f"src-{i}"
        )
    assert newest is not None
    folded = await _snapshot(record.engine, table)
    await _reset_head(record.engine, table)
    await store.rebuild_heads(scope=scope, through_id=newest)
    return folded, await _snapshot(record.engine, table)


async def _place_list(record, table):
    store = PresenceStore(
        record.engine,
        registration=record.registration,
        aggregate_graph=SqlCognitiveGraph(record.engine),
    )
    original = SavedPlace(
        record.circle, "kept", "Fixture old name", *_HOMES[0], _START, radius_m=80
    )
    removed = replace(original, place_id="removed")
    final = replace(original, name="Fixture current name", updated_ms=_START + _MIN)
    await store.replace_places(
        circle_id=record.circle, places=[original, removed], observed_persons=_PEOPLE
    )
    await store.replace_places(circle_id=record.circle, places=[final], observed_persons=_PEOPLE)
    folded = await _snapshot(record.engine, table)
    await _reset_head(record.engine, table)
    await store.replace_places(circle_id=record.circle, places=[final], observed_persons=_PEOPLE)
    rebuilt = await _snapshot(record.engine, table)
    assert {row["place_id"] for row in folded[0]} == {"kept"}
    assert {row["place_id"] for row in rebuilt[0]} == {"kept"}
    return folded, rebuilt


async def _support_head(record, table):
    from datetime import UTC, datetime, timedelta

    at = datetime(2026, 1, 1, tzinfo=UTC)
    later = at + timedelta(days=1)
    await _evidence(record.engine, [("signal", at, "first"), ("discord", later, "second")])
    builder = claim_support(record.engine, zone=HONG_KONG)
    assert await builder.rebuild(unit=record.unit, claim_id="generated-claim", at=later) == 2
    async with record.engine.begin() as conn:
        assert await tombstone_items(conn, MESSAGES, MESSAGES.c.body == "second")
    assert await builder.rebuild(unit=record.unit, claim_id="generated-claim", at=later) == 1
    folded = await _snapshot(record.engine, table)
    await _reset_head(record.engine, table)
    assert await builder.rebuild(unit=record.unit, claim_id="generated-claim", at=later) == 1
    return folded, await _snapshot(record.engine, table)


async def _verdict_head(record, table):
    at = epoch_ms(_WATERMARK)
    await _intention(
        record.engine, "generated-verdict-intention", "untyped", "Generated condition",
        unit=record.unit, asserted_at=epoch_ms(_START), deadline=at,
        origin_room=f"signal:{dict(record.rooms)['signal']}",
    )
    verifier = intention_verifier(
        record.engine, lambda: at, max_poll_gap_seconds=900, room_slots=FakeRoomSlots({}),
    )
    await verifier.run_once()
    folded = await _snapshot(record.engine, table)
    async with record.engine.begin() as conn:
        await conn.execute(sa.delete(GRAPH_STIMULUS).where(
            GRAPH_STIMULUS.c.unit == record.unit, GRAPH_STIMULUS.c.kind == "verdict",
        ))
    await _reset_head(record.engine, table)
    await verifier.run_once()
    return folded, await _snapshot(record.engine, table)


async def _tally_head(record, table):
    graph = SqlCognitiveGraph(record.engine)
    at = epoch_ms(_WATERMARK)
    unit = record.unit
    lesson, intention = "generated-lesson-head", "generated-resting-intention"
    shared = {"unit": unit, "exposure": "internal", "writer": "fixture", "asserted_at": at}
    await graph.create(CLAIM, {
        **shared, "id": lesson, "kind": "claim", "basis": "inferred", "part": "lesson",
        "content": "Confirm the plan before setting out.", "reasoning": "induced",
        "confidence": "high", "state": "live",
    })
    await _intention(
        record.engine, intention, "untyped", "Generated condition",
        unit=unit, asserted_at=epoch_ms(_START), deadline=at,
        origin_room=f"signal:{dict(record.rooms)['signal']}",
    )
    await graph.create(EDGE, {
        **shared, "id": "generated-resting-edge", "kind": "edge", "basis": "committed",
        "state": "live", "type": "rests_on", "src_id": intention, "dst_id": lesson,
    })
    async with record.engine.begin() as conn:
        await conn.execute(sa.update(INTENTION).where(
            INTENTION.c.unit == unit, INTENTION.c.id == intention,
        ).values(state="ended", ending="achieved", ended_at=at))
    await intention_verifier(
        record.engine, lambda: at, max_poll_gap_seconds=900, room_slots=FakeRoomSlots({}),
    ).run_once()
    folded = await _snapshot(record.engine, table)
    assert [(row["support"], row["contradiction"]) for row in folded[0]] == [(1, 0)]
    await _reset_head(record.engine, table)
    async with record.engine.begin() as conn:
        await rebuild_lesson_tally(conn, graph, unit=unit, claim_id=lesson, at=at)
    return folded, await _snapshot(record.engine, table)


async def _deed_head(record, table):
    room = f"signal:{dict(record.rooms)['signal']}"
    context = replace(
        PASS, unit=record.unit, room=room, occasion="called", pass_id="generated-pass",  # noqa: S106
    )
    authority = ActAuthority(record.unit, room=room, pass_context=context)
    envelope = ActEnvelope(SqlActStore(record.engine, record.registration))
    with act_pass(authority, envelope):
        await envelope.record_tool(
            authority, 0, {"name": "web_search", "toolUseId": "use-1", "input": {}}, "ok", {},
        )
        await record_pass_handoff_note("Check the plan tomorrow.")
        await settle_pass()
    folded = await _snapshot(record.engine, table)
    async with record.engine.begin() as conn:
        await conn.execute(table.update().values(text="broken", items=[]))
    assert await _snapshot(record.engine, table) != folded
    async with record.engine.begin() as conn:
        await rebuild_deed(conn, record.unit, "generated-pass", False, datetime.now(UTC))
    return folded, await _snapshot(record.engine, table)


@pytest.fixture(scope="module")
async def activity_builds(pg_admin, pg_template):
    # Hold the same semantic clock for an incremental fold and an independent replay.
    events = [observation(p, t, *((GAME,) if t < 90 else ()))
              for t in (0, 60, *range(90, 391, 60)) for p in "ab"]
    with _pg_database(pg_admin, pg_template) as left, _pg_database(pg_admin, pg_template) as right:
        incremental, replayed = create_sql_engine(left), create_sql_engine(right)
        try:
            world = World(incremental)
            world.now = events[-1].observed_at
            for event in events:
                await world.feed(event)
            await World(replayed).feed(*events)
            yield incremental, replayed
        finally:
            await incremental.dispose()
            await replayed.dispose()


@pytest.fixture
def aggregate_db(request, family):
    if family in ("activity_session", "rollup_coplay"):
        return request.getfixturevalue("activity_builds")
    fixture = "clean_pg_url" if AGGREGATE_FAMILIES[family] == "head" else "builds"
    return request.getfixturevalue(fixture)


@pytest.mark.parametrize(
    "family",
    [
        name
        for name, kind in AGGREGATE_FAMILIES.items()
    ],
)
async def test_each_aggregate_rebuilds_the_same_live_rows_and_registry(family, aggregate_db):
    table = METADATA.tables[family]
    if family in ("activity_session", "rollup_coplay"):
        incremental, replayed = aggregate_db
        assert await _snapshot(incremental, table) == await _snapshot(replayed, table)
        return
    if AGGREGATE_FAMILIES[family] == "head":
        # Each head family owns a fresh Record and registry.
        engine = create_sql_engine(aggregate_db)
        try:
            record = RollupFixture(engine, people=_PEOPLE)
            builders = {
                "platform_object_state": _platform_heads,
                "presence_places": _place_list,
                "claim_support": _support_head,
                "intention_verdict": _verdict_head,
                "lesson_tally": _tally_head,
                "graph_deed": _deed_head,
            }
            incremental, rebuilt = await builders[family](record, table)
            assert incremental == rebuilt
        finally:
            await engine.dispose()
        return

    engine, (first, second, rebuild) = aggregate_db
    if family == "graph_exchange":
        incremental = await _snapshot(engine, table)
        async with engine.begin() as conn:
            await conn.execute(table.update().where(table.c.state == "live").values(text="broken"))
        assert await _snapshot(engine, table) != incremental
        async with engine.begin() as conn:
            assert await SqlExchanges().rebuild_exchanges(conn) == len(incremental[0])
        assert await _snapshot(engine, table) == incremental
        return
    reference = await _snapshot(engine, table, build=rebuild)
    for build in (first, second):
        assert await _snapshot(engine, table, build=build) == reference
