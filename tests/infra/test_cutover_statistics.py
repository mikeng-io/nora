"""The cutover builds the statistics around the settle, so every evidence count stays true."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from nora.analytics.__main__ import _run_built, _tick
from nora.analytics.composition import AnalyticsDependencies
from nora.infra.sql import create_sql_engine
from nora.infra.sql.cognitive_graph_schema import CLAIM, CLAIM_SUPPORT, EDGE, REGISTRY
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.item_registration import epoch_ms
from nora.infra.sql.schema import MESSAGES, PRESENCE_STAYS, ROLLUP_BUILD
from nora.memory.adapters.cutover_check import check_settled
from nora.memory.adapters.cutover_settle import SettleInputs, plan_settle, settle
from nora.memory.domain.cutover_settle import SettleRulings
from tests.infra.rollup_fixtures import RollupFixture

_T0 = 1_767_312_000_000
_MIN = 60_000
_HERE, _NEAR, _FAR = (22.40, 114.10), (22.4065, 114.10), (22.30, 114.20)
_LAST_READING = _T0 + 200 * _MIN  # of the slowest source; the old version read on to _OLD_END
_OLD_END = _T0 + 300 * _MIN


@pytest.fixture
async def engine(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        yield engine
    finally:
        await engine.dispose()


async def _stays(record) -> dict[int, str]:
    """The current build's stays by the minute they began."""
    p, b = PRESENCE_STAYS.c, ROLLUP_BUILD.c
    async with record.engine.connect() as conn:
        rows = await conn.execute(sa.select(p.started_ts, p.graph_id).join(
            ROLLUP_BUILD, b.id == p.build_id,
        ).where(b.status == "current", p.state == "live"))
        return {(row.started_ts - _T0) // _MIN: row.graph_id for row in rows}


async def _believe(record, claim_id: str, stay: str) -> None:
    graph, at = SqlCognitiveGraph(record.engine), epoch_ms(_T0)
    scope = {"unit": record.unit, "exposure": "internal", "writer": "fixture", "asserted_at": at,
             "state": "live"}
    await graph.create(CLAIM, {
        **scope, "id": claim_id, "kind": "claim", "basis": "inferred", "part": "fact",
        "reasoning": "deduced", "confidence": "high", "content": {"text": claim_id},
    })
    await graph.create(EDGE, {
        **scope, "id": f"edge:{claim_id}", "kind": "edge", "basis": "computed", "type": "cites",
        "src_id": claim_id, "dst_id": stay,
    })


async def _as_imported(record, engine) -> None:
    """The old version's statistics with claims that cite stays of both versions."""
    person = record.people[0]
    visits = ((_HERE, 0, 30), (_NEAR, 32, 62), (_FAR, 70, 140), (_HERE, 150, 200), (_FAR, 210, 214))
    for place, start, end in visits:
        for minute in range(start, end + 1, 2):
            await record.fix(person, _T0 + minute * _MIN, lat=place[0], lng=place[1])
    await record.health("discord", "", "transition", "up", _LAST_READING)
    said = await record.message("signal", _T0 + 205 * _MIN, person=person, body="Generated words")
    await record.runner.rebuild(through_ms=_OLD_END)
    new = await _stays(record)
    # The old version saw one stay in the two near places. Its switch leaves the new version's stay
    # as the import does: registered, tombstoned and in no current row.
    await RollupFixture(engine, stay_radius_m=1000).runner.rebuild(through_ms=_OLD_END)
    old = await _stays(record)
    assert (sorted(new), sorted(old)) == ([0, 32, 70, 150], [0, 70, 150])
    async with engine.begin() as conn:
        assert await conn.scalar(sa.select(REGISTRY.c.state).where(
            REGISTRY.c.id == new[32])) == "tombstoned"
        # A message hidden after the build keeps the first rebuild at the old version's end.
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == said).values(
            hidden_at=_OLD_END))
    await _believe(record, "only the new version has it", new[32])
    await _believe(record, "only the old version has it", old[0])
    await _believe(record, "still going on at the last reading", old[150])


def _deps(record) -> AnalyticsDependencies:
    return AnalyticsDependencies(
        runner=record.runner, persons=None, subjects=(), metrics=record.metrics, metrics_port=0,
        tick_seconds=0.0,
    )


def _inputs(record) -> SettleInputs:
    began = epoch_ms(_T0)
    return SettleInputs(
        stop=epoch_ms(_OLD_END), snapshot_at=began, backfill_began={record.unit: began},
        rooms=record.policy, person=lambda person: person, registration=record.registration,
        self_ids=lambda _platform: frozenset({"generated-nora"}), opted_out=frozenset(),
    )


async def _builds(engine) -> list[int]:
    async with engine.connect() as conn:
        return list(await conn.scalars(sa.select(ROLLUP_BUILD.c.id).order_by(ROLLUP_BUILD.c.id)))


@pytest.mark.parametrize(("before_the_settle", "stale"), [(2, 0), (1, 1), (0, 2)])
async def test_two_rebuilds_before_the_settle_and_one_after_keep_every_count(
    engine, before_the_settle, stale,
) -> None:
    record = RollupFixture(engine)
    await _as_imported(record, engine)
    deps, inputs = _deps(record), _inputs(record)

    for _ in range(before_the_settle):
        await _run_built(deps, rebuild=True)
    assert (await plan_settle(engine, inputs)).questions == ()
    await settle(engine, inputs, SettleRulings())
    await _run_built(deps, rebuild=True)

    checked = await check_settled(engine, inputs, owed=0)
    assert checked.counts["stale_support"] == stale
    if stale:
        assert checked.failures == ("stale_support",)
        return
    assert checked.failures == ()
    s = CLAIM_SUPPORT.c
    async with engine.connect() as conn:
        counts = dict((await conn.execute(sa.select(s.claim_id, s.support_count))).tuples().all())
    assert counts == {
        "only the new version has it": 1, "only the old version has it": 0,
        "still going on at the last reading": 0,
    }
    built = await _builds(engine)
    await _tick(deps, {}, {})
    assert await _builds(engine) == built, "the first start finds nothing to build"


async def test_the_check_finds_a_cited_stay_that_only_an_old_build_holds(engine) -> None:
    record = RollupFixture(engine)
    await _as_imported(record, engine)

    async def left() -> int:
        checked = await check_settled(engine, _inputs(record), owed=0)
        return checked.counts["cited_only_in_old_builds"]

    await _run_built(_deps(record), rebuild=True)
    assert await left() == 0
    # A build that never became current registers its stays, and no switch retires them.
    await RollupFixture(engine, stay_radius_m=1000).runner.rebuild(
        through_ms=_OLD_END, switch=False)
    assert await left() == 1
    async with engine.begin() as conn:
        await conn.execute(sa.update(EDGE).where(
            EDGE.c.id == "edge:only the old version has it").values(state="retired"))
    assert await left() == 0, "nobody reads a row that nothing cites"
