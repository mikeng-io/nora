"""One reading, whoever may use it, and results that can be tested again from it."""

# ruff: noqa: F811 - pytest resolves the imported engine fixture.

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.analytics.units import UnitConfig
from nora.domain.models import PersonRef
from nora.domain.rollup import HealthRow
from nora.domain.source_coverage import CoverageReference, judge
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    EXPIRED_COVERAGE,
    GRAPH_STIMULUS,
    INTENTION_VERDICT,
    REGISTRY,
)
from nora.infra.sql.item_registration import (
    RegistrationScope,
    RuntimeRevisions,
    SqlItemRegistration,
)
from nora.infra.sql.item_retention import prune_sources
from nora.infra.sql.presence_event_schema import PRESENCE_MEMBER_STATE
from nora.infra.sql.presence_events import prove_presence
from nora.infra.sql.rollups import SqlRollupStore
from nora.infra.sql.schema import ROW_HISTORY, SOURCE_HEALTH
from nora.infra.sql.source_coverage import coverage_rows
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.memory.adapters.stored_row_registration import SqlStoredRows
from nora.memory.app.register_stored_rows import RegisterStoredRows
from nora.persons import Persons
from nora.policy import Conversation, Policy
from tests.infra.rollup_fixtures import RollupFixture
from tests.infra.test_absence import _END, _SIX_HOURS, _run, _silent_span
from tests.infra.test_condition_matcher import _health, _intention
from tests.infra.test_intention_verify import (
    _BEFORE,
    _DEADLINE,
    _INSIDE,
    _PERSON_EVENT,
    _tick,
)
from tests.infra.test_item_registration import _AT, _UNIT, engine  # noqa: F401
from tests.infra.test_presence_events import _MIN, _T0, _events, _located, _polls, _stay
from tests.infra.test_presence_events import _run as _presence_run

_DAY = timedelta(days=1)


async def _values(engine, *columns):
    async with engine.connect() as conn:
        return (await conn.execute(sa.select(*columns))).all()


async def _read(engine, reference, unit):
    async with engine.connect() as conn:
        return await coverage_rows(conn, reference, unit=unit)


def _whole(source, start, end, *, recorded=None):
    through = int(end.timestamp() * 1000)
    return CoverageReference(
        "silence", (source,), int(start.timestamp() * 1000), through, through,
        through if recorded is None else int(recorded.timestamp() * 1000), 900_000)


async def test_a_source_shared_by_units_leaves_one_reading_outside_the_graph(engine):
    rooms = tuple(
        Conversation("signal", frozenset({f"room-{unit}"}), frozenset({"person"}),
                     primary_id=f"room-{unit}", unit=unit)
        for unit in ("first", "second"))
    policy = Policy(rooms, _by_id={("signal", room.primary_id): room for room in rooms})
    persons = Persons({"person": PersonRef("person", "person")}, {("signal", "person"): "person"})
    log = SqlSourceHealthLog(engine, clock=lambda: _T0 / 1000, registration=SqlItemRegistration(
        RegistrationScope(policy, persons), RuntimeRevisions({}, policy, persons)))
    assert await log.record(
        source="signal", scope="", event="transition", outcome="up", at_ms=_T0)

    assert await _values(engine, SOURCE_HEALTH.c.units) == [(["first", "second"],)]
    for column in (REGISTRY.c.id, EDGE.c.id, GRAPH_STIMULUS.c.graph_id, ROW_HISTORY.c.id):
        assert await _values(engine, column) == [], column

    at = datetime.fromtimestamp(_T0 / 1000, UTC)
    reference = _whole(("signal", ""), at, at)
    found = [HealthRow("signal", "", "transition", "up", _T0)]
    assert await _read(engine, reference, "first") == found
    assert await _read(engine, reference, "second") == found
    assert await _read(engine, reference, "outsider") == []


async def test_a_reading_no_unit_was_admitted_to_is_never_placed_later(engine):
    def scope(*units):
        rooms = tuple(
            Conversation("signal", frozenset({f"room-{unit}"}), frozenset({"person"}),
                         primary_id=f"room-{unit}", unit=unit) for unit in units)
        policy = Policy(rooms, _by_id={("signal", room.primary_id): room for room in rooms})
        return RegistrationScope(policy, Persons({}, {})), policy
    before, policy = scope()
    log = SqlSourceHealthLog(engine, clock=lambda: _T0 / 1000, registration=SqlItemRegistration(
        before, RuntimeRevisions({}, policy, Persons({}, {}))))
    assert await log.record(
        source="signal", scope="", event="transition", outcome="up", at_ms=_T0)

    admitted, _ = scope("later")
    await RegisterStoredRows(SqlStoredRows(engine, admitted)).run()

    assert await _values(engine, SOURCE_HEALTH.c.units) == [([],)]
    at = datetime.fromtimestamp(_T0 / 1000, UTC)
    assert await _read(engine, _whole(("signal", ""), at, at), "later") == []


async def test_a_unit_uses_only_readings_taken_while_it_was_admitted(engine):
    for minute, units in ((0, ["u1"]), (1, ["u1", "u2"]), (2, ["u2"]), (3, None), (4, [])):
        at = _AT + timedelta(minutes=minute)
        async with engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH).values(
                source="presence", scope="near", event="poll", outcome="ok", detail="",
                at_ms=int(at.timestamp() * 1000), recorded_at=at, units=units))
    reference = _whole(("presence", "near"), _AT, _AT + timedelta(minutes=5))

    async def minutes(unit):
        return [(row.at_ms - reference.from_ms) // _MIN
                for row in await _read(engine, reference, unit)]
    assert await minutes("u1") == [0, 1]
    assert await minutes("u2") == [1, 2]
    assert await minutes(None) == [0, 1, 2, 3, 4]

    async with engine.begin() as conn:
        await conn.execute(sa.update(SOURCE_HEALTH).where(
            SOURCE_HEALTH.c.units.is_(None)).values(revoked=True))
    assert await minutes(None) == [0, 1, 2, 4]


async def test_a_reading_recorded_after_the_watermark_is_not_used(engine):
    late = _AT + timedelta(minutes=3)
    await _health(engine, "signal", "up", at=_AT)
    await _health(engine, "signal", "down", at=_AT + timedelta(minutes=1), recorded_at=late)
    window = ("signal", ""), _AT, _AT + timedelta(minutes=2)

    async def outcomes(recorded):
        rows = await _read(engine, _whole(*window, recorded=recorded), _UNIT)
        return [row.outcome for row in rows]
    assert await outcomes(late - timedelta(milliseconds=1)) == ["up"]
    assert await outcomes(late) == ["up", "down"]


async def test_a_response_reads_its_platforms_adapter_whichever_units_share_it(engine):
    """The adapter is one process. Its state before a unit joined still holds for that unit."""
    for second, (outcome, units, revoked) in enumerate((
        ("up", ["earlier"], False), ("down", [], True), ("up", None, False))):
        at = _AT + timedelta(seconds=second)
        async with engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH).values(
                source="signal", scope="", event="transition", outcome=outcome, detail="",
                at_ms=int(at.timestamp() * 1000), recorded_at=at, units=units, revoked=revoked))
    start = int(_AT.timestamp() * 1000)
    rows = await SqlRollupStore(engine).adapter_transitions(
        platforms=["signal"], start_ms=start, through_ms=start + 5_000)
    assert [(row.outcome, row.at_ms - start) for row in rows] == [("up", 0), ("up", 2_000)]


async def test_a_presence_event_is_proved_again_from_its_own_reference(engine):
    record = RollupFixture(engine)
    person = record.people[0]
    await _polls(record, until_min=25)
    await _presence_run(record, -5)
    await _stay(record, person, 0, 30)
    await _presence_run(record, 20)
    (event,) = (await _events(record)).values()
    reference = CoverageReference.from_json(event["coverage"])
    assert (reference.state, reference.rule, reference.sources) == (
        "covered", "presence_event", (("presence", record.circle),))
    assert (reference.from_ms, reference.to_ms) == (event["proof_from_ts"], event["proof_to_ts"])

    async def again():
        async with engine.connect() as conn:
            return await prove_presence(
                conn, replace(reference, state="unknown"), person_id=person)
    # Learned later, whether later in time or about the interval itself: neither counts.
    await record.health("presence", record.circle, "poll", "error", _T0 + 21 * _MIN)
    await _located(record, person, 40, "sharing_off")
    await _health(engine, "presence", "error", record.unit, record.circle, event="poll",
                  at=datetime.fromtimestamp(reference.from_ms / 1000, UTC),
                  recorded_at=datetime.fromtimestamp(reference.recorded_ms / 1000 + 1, UTC))
    assert await again() == reference

    async with engine.begin() as conn:
        await conn.execute(sa.delete(SOURCE_HEALTH))
    assert (await again()).state == "unknown"


async def test_a_writer_whose_clock_runs_ahead_still_proves_a_presence_event(engine):
    record = RollupFixture(engine)
    await _polls(record, until_min=25)
    ahead = datetime.now(UTC) + timedelta(hours=1)
    async with engine.begin() as conn:
        await conn.execute(sa.update(SOURCE_HEALTH).values(recorded_at=ahead))
        await conn.execute(sa.update(PRESENCE_MEMBER_STATE).values(recorded_at=ahead))
    await _presence_run(record, -5)
    await _stay(record, record.people[0], 0, 30)
    await _presence_run(record, 20)
    (event,) = (await _events(record)).values()
    assert CoverageReference.from_json(event["coverage"]).state == "covered"


@pytest.mark.parametrize(("readings", "state", "ending"), [
    ([(_BEFORE, "up"), (_INSIDE, "up")], "covered", "leaked"),
    ([(_BEFORE, "up"), (_INSIDE, "down")], "outage", "unknown"),
    ([(_BEFORE, "up")], "unknown", "unknown"),
])
async def test_a_verdict_keeps_why_its_window_was_or_was_not_proved(
    engine, readings, state, ending,
):
    await _intention(engine, "due", "identity_event", _PERSON_EVENT, deadline=_DEADLINE)
    for at, outcome in readings:
        await _health(engine, "signal", outcome, at=at)
    await _tick(engine)
    v = INTENTION_VERDICT.c
    (verdict,) = await _values(engine, v.ending, v.coverage)
    reference = CoverageReference.from_json(verdict.coverage)
    assert (verdict.ending, reference.state, reference.sources) == (
        ending, state, (("signal", ""),))

    async with engine.begin() as conn:
        await conn.execute(sa.delete(INTENTION_VERDICT))
    await _tick(engine)
    assert await _values(engine, v.ending, v.coverage) == [(ending, verdict.coverage)]

    await _health(engine, "signal", "up", at=_INSIDE, recorded_at=_DEADLINE + _DAY)
    await _health(engine, "signal", "down", at=_DEADLINE + _DAY)
    assert judge(
        replace(reference, state="unknown"), await _read(engine, reference, _UNIT),
    ) == reference


async def test_a_verdict_that_tested_no_window_refers_to_none(engine):
    await _intention(engine, "due", "identity_event", _PERSON_EVENT, deadline=_DEADLINE,
                     drop=("deadline", {"at": _AT.isoformat()}))
    await _tick(engine)
    v = INTENTION_VERDICT.c
    assert await _values(engine, v.ending, v.coverage) == [("dropped", None)]


async def test_an_absence_refers_to_every_source_it_was_proved_from(engine):
    record = RollupFixture(engine, config=UnitConfig(
        deviation_silence_days=1, tz_name="UTC", health_max_poll_gap_seconds=_SIX_HOURS / 1000,
    ))
    await _silent_span(record)
    await _run(record)
    s = GRAPH_STIMULUS.c
    (stored,) = [row.coverage for row in await _values(engine, s.kind, s.coverage)
                 if row.kind == "absence"]
    reference = CoverageReference.from_json(stored)
    assert reference.state == "covered"
    assert set(reference.sources) == {
        ("presence", record.circle), *((platform, "") for platform, _ in record.rooms)}
    assert reference.observed_ms == _END

    rows = await _read(engine, reference, record.unit)
    assert judge(replace(reference, state="unknown"), rows) == reference
    for source in reference.sources:
        left = [row for row in rows if (row.source, row.scope) != source]
        assert judge(reference, left).state == "unknown", source


async def test_expired_readings_leave_each_admitted_unit_a_gap_and_prove_nothing(engine):
    now = _AT + 10 * _DAY
    old, new = now - 8 * _DAY, now - _DAY
    for at, units in ((old, ["u1", "u2"]), (old + timedelta(hours=1), ["u1"]),
                      (old, None), (new, ["u1", "u2"])):
        async with engine.begin() as conn:
            await conn.execute(sa.insert(SOURCE_HEALTH).values(
                source="signal", scope="", event="transition", outcome="up", detail="",
                at_ms=int(at.timestamp() * 1000), recorded_at=at, units=units))
    window = replace(
        _whole(("signal", ""), new - timedelta(hours=1), new),
        max_gap_ms=10 * _DAY // timedelta(milliseconds=1),
    )
    assert judge(window, await _read(engine, window, "u1")).state == "covered"

    assert await prune_sources(engine, {"source_health": 7}, None, now=now) == 3

    e = EXPIRED_COVERAGE.c
    assert sorted(await _values(engine, e.unit, e.source, e["from"], e["to"])) == [
        ("u1", "source_health", old, old + timedelta(hours=1)),
        ("u2", "source_health", old, old),
    ]
    assert len(await _values(engine, SOURCE_HEALTH.c.id)) == 1
    assert judge(window, await _read(engine, window, "u1")).state == "unknown"
