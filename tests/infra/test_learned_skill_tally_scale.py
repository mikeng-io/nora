"""The tick's learned-skill re-tally at scale (code-standards «Postgres and Alembic»). A unit's
deeds grow forever, so the per-tick check reads only deeds inside the recount window; a recount
reads the skill's own loads since it was written. History copies one real loading pass, at two
sizes, all after the skill and before the window; row work and time of both reads are measured.
"""

from __future__ import annotations

import json
import time
from datetime import timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_DEED, REGISTRY
from nora.memory.adapters.lesson_tally import resting_verdict_paths, skills_to_recount
from nora.memory.adapters.skill_reads import loaded_answers
from tests.infra.test_retrieval_scope import AT
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_skill_admission import (
    UNIT,
    admit,
    answered_deed,
    service,
    three_deeds,
    written_before_its_loads,
)
from tests.infra.test_skill_admission import (
    checker as checker,
)

SIZES = (500, 2000)


async def _history(scenario, seed: str, start: int, stop: int) -> None:
    """Copies of the seed pass that loaded the skill, one a minute before it."""
    async with scenario.engine.begin() as conn:
        row = dict((await conn.execute(sa.select(GRAPH_DEED).where(
            GRAPH_DEED.c.graph_id == seed))).mappings().one())
        kind = await conn.scalar(sa.select(REGISTRY.c.kind).where(REGISTRY.c.id == seed))
        copies = [{**row, "graph_id": f"{seed}-{n}", "pass_id": f"{row['pass_id']}-{n}",
                   "occurred_at": AT - timedelta(minutes=n + 1),
                   "asserted_at": AT - timedelta(minutes=n + 1)} for n in range(start, stop)]
        await conn.execute(sa.insert(REGISTRY), [
            {"id": copy["graph_id"], "unit": UNIT, "kind": kind, "table_name": "graph_deed"}
            for copy in copies])
        await conn.execute(sa.insert(GRAPH_DEED), copies)


def _rows(plan: Any, table: str) -> int:
    """Rows the executor actually produced from `table`'s scans, over every loop."""
    total = 0
    if isinstance(plan, dict):
        if plan.get("Relation Name") == table:
            total += plan.get("Actual Rows", 0) * plan.get("Actual Loops", 1)
        for value in plan.values():
            total += _rows(value, table)
    elif isinstance(plan, list):
        total += sum(_rows(value, table) for value in plan)
    return total


async def _quiet_tick(scenario, now) -> tuple[int, float]:
    sql = str(skills_to_recount(UNIT, now).compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    async with scenario.engine.connect() as conn:
        started = time.perf_counter()
        plan = (await conn.exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + sql)).scalar_one()
        elapsed = time.perf_counter() - started
    plan = json.loads(plan) if isinstance(plan, str) else plan
    return _rows(plan, "graph_deed"), elapsed


async def _recount(scenario, skill, now) -> tuple[tuple[int, int], float]:
    async with scenario.engine.connect() as conn:
        row = (await conn.execute(sa.select(CLAIM).where(CLAIM.c.id == skill.id))).mappings().one()
        started = time.perf_counter()
        counts = await loaded_answers(conn, UNIT, row, resting_verdict_paths(UNIT, skill.id), now)
        return counts, time.perf_counter() - started


async def test_the_quiet_tick_reads_no_history_and_a_recount_reads_only_the_skills_loads(
    scenario, checker,
):
    skill = await written_before_its_loads(
        scenario, await admit(service(scenario, checker), await three_deeds(scenario)))
    async with scenario.engine.begin() as conn:  # written well before all of the history
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == skill.id).values(
            asserted_at=AT - timedelta(days=30)))
    seed = await answered_deed(scenario, "seed", calls=(("skills", {"skill_name": "rain-report"}),))
    readings = {}
    start = 0
    for size in SIZES:
        await _history(scenario, seed, start, size)
        start = size
        async with scenario.engine.connect() as conn:
            await conn.exec_driver_sql("ANALYZE graph_deed")
        quiet = await _quiet_tick(scenario, AT + timedelta(days=10))
        recount = await _recount(scenario, skill, AT + timedelta(days=2))
        readings[size] = (quiet, recount)
    print("learned-skill tally scale:", {
        size: {"quiet_tick_deed_rows": quiet[0], "quiet_tick_ms": round(quiet[1] * 1000, 1),
               "recount_ms": round(recount[1] * 1000, 1), "recount": recount[0]}
        for size, (quiet, recount) in readings.items()})
    small, large = (readings[size] for size in SIZES)
    # The quiet tick ranges no deed history at either size.
    assert small[0][0] == large[0][0] == 0
    # Copies have no answer of their own, so only the seed's load counts, at both sizes.
    assert small[1][0] == large[1][0] == (1, 0)
