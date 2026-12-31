"""From any version of a row to its current one: in one look, and as far as its readers may know."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import timedelta
from random import Random

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    ENTITY,
    GRAPH_RESTORE_REVOCATION,
    INTENTION,
)
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_edges import advance_revisions
from nora.memory.adapters.query_engine_refusals import latest_revisions
from nora.memory.domain.query_engine import REVISIONS_UNREAD, GraphReadBudget, GraphReadTime
from tests.fixtures.graph_query_measurements import _statement_count
from tests.infra.test_retrieval_scope import AT, DM, READ, SPOKEN, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention

NOW = AT + timedelta(days=1)
BUDGET = GraphReadBudget(200, 200, 400, 200, 30)
KEPT_BACK = Lineage.of({ROW: (message(f"signal:{DM}"),)}).to_json()


@asynccontextmanager
async def _reading(scenario, time=None):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = SqlGraphQueryEngine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access))
    async with engine.open_audience(READ, frozenset(), time or GraphReadTime(NOW), BUDGET) as read:
        yield read


async def _chain(scenario, name: str, versions: int, **changed) -> None:
    """`name-0` and what it was changed to, `changed` naming what is special of one version."""
    for n in range(versions):
        await scenario.claim(f"{name}-{n}", **{
            "state": "live" if n == versions - 1 else "superseded",
            "replaces": f"{name}-{n - 1}" if n else None,
            "asserted_at": AT + timedelta(minutes=n), **changed.get(f"v{n}", {})})


async def _now(scenario, *ids: str, time=None) -> tuple[dict[str, str], str | None, int]:
    """What each of `ids` is now, why one is not told, and in how many looks."""
    async with _reading(scenario, time) as read:
        opened = await read.open_rows(ids, projection="structure")
        with _statement_count(scenario.engine) as looks:
            current, cut = await advance_revisions(
                read, {row.graph_id: row for row in opened.values})
        assert (await read.resolve_rows(ids)).cause == (REVISIONS_UNREAD if cut else None)
    return {root: row.graph_id for root, row in current.items()}, cut, len(looks)


async def test_the_forty_sixth_version_is_as_near_as_the_next(scenario):
    await _chain(scenario, "short", 2)
    await _chain(scenario, "long", 47)
    near, _, looks = await _now(scenario, "short-0")
    far, cut, as_many = await _now(scenario, "long-0")
    assert (near, far, cut) == ({"short-0": "short-1"}, {"long-0": "long-46"}, False)
    assert looks == as_many <= 3
    both, *_ = await _now(scenario, "long-46", "long-7", "short-1", "short-0")
    assert both == {"long-46": "long-46", "long-7": "long-46",
                    "short-1": "short-1", "short-0": "short-1"}
    assert (await _now(scenario, "short-1"))[2] == 0, "what was not replaced asks nothing"


async def test_a_version_its_readers_may_not_know_ends_the_way(scenario):
    await _chain(scenario, "note", 5, v2={"lineage": KEPT_BACK, "origin_room": f"signal:{DM}"})
    now, cut, _ = await _now(scenario, "note-0", "note-3")
    assert now == {"note-0": "note-1", "note-3": "note-4"} and not cut
    async with _reading(scenario) as read:
        shown = (await read.resolve_rows(("note-0", "note-3"))).values
        assert [row.graph_id for row in shown] == ["note-4"], "it is not told that there is more"
        # A pass judges a row at its current version, and asks of none between.
        assert await latest_revisions(read, ("note-0",)) == {"note-0": "note-4"}


async def test_a_version_that_was_taken_back_ends_the_way(scenario):
    await _chain(scenario, "note", 4)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit=UNIT, key_kind="graph", key_value="note-2"))
    async with _reading(scenario) as read:
        opened = await read.open_rows(("note-0", "note-1", "note-2"), projection="structure")
        roots = {row.graph_id: row for row in opened.values}
        assert (await advance_revisions(read, roots)) == (await _step_by_step(read, roots), False)


async def test_a_merge_goes_before_a_change_and_is_followed_on(scenario):
    for name in ("was", "mine", "theirs", "last"):
        await scenario.entity(name, **({"replaces": "was"} if name == "mine" else {}))
    assert (await _now(scenario, "was"))[0] == {"was": "mine"}
    await write_edge(scenario, "was", "theirs", "merged_into", lineage=SPOKEN)
    await write_edge(scenario, "theirs", "last", "merged_into", lineage=SPOKEN)
    now, cut, _ = await _now(scenario, "was", "mine")
    assert now == {"was": "last", "mine": "mine"} and not cut


async def test_versions_that_go_round_cost_only_themselves(scenario):
    for name in ("one", "other", "beside", "beside-now"):
        await scenario.entity(name, **({"replaces": "beside"} if name == "beside-now" else {}))
    await write_edge(scenario, "one", "other", "merged_into", lineage=SPOKEN)
    await write_edge(scenario, "other", "one", "merged_into", lineage=SPOKEN)
    now, cut, _ = await _now(scenario, "one", "beside")
    assert now == {"beside": "beside-now"} and cut


async def _step_by_step(read, roots):
    """The way as it was followed before, one version after the other and each asked for alone."""
    current = dict(roots)
    while True:
        ids = [row.graph_id for row in current.values() if row.state == "superseded"
               or (row.kind == "entity" and row.possible_successor is not False)]
        following: dict[str, str] = {}
        for table in (CLAIM, ENTITY, INTENTION):
            following |= dict((await read._conn.execute(sa.select(
                table.c.replaces, table.c.id).where(table.c.replaces.in_(ids)))).tuples().all())
        merges = (await read._conn.scalars(sa.select(EDGE.c.id).where(
            EDGE.c.src_id.in_(ids), EDGE.c.type == "merged_into"))).all()
        for row, _ in await read._open(tuple(merges), "structure"):
            if row.state == "live":
                following[row.edge.source] = row.edge.target
        rows = {row.graph_id: row for row, _ in await read._open(
            tuple(following.values()), "structure")}
        further = {root: rows[after] for root, row in current.items()
                   if (after := following.get(row.graph_id)) in rows}
        if not further:
            return current
        current |= further


@pytest.mark.parametrize("seed", range(4))
async def test_every_way_ends_where_it_ended_step_by_step(scenario, seed):
    """Ways of all lengths, with versions kept back, taken back, removed or of a later day, merges
    known and unknown, now and at two past clocks."""
    chance, names, half = Random(seed), [], AT + timedelta(minutes=4)
    cut = None
    for way in range(12):
        kind, length = chance.choice(("claim", "entity", "intention")), chance.randint(1, 9)
        for n in range(length):
            name = f"{kind}-{way}-{n}"
            names.append(name)
            fields = {"asserted_at": AT + timedelta(minutes=n),
                      "replaces": f"{kind}-{way}-{n - 1}" if n else None}
            if chance.random() < 0.12:
                fields |= {"lineage": KEPT_BACK, "origin_room": f"signal:{DM}"}
            last = n == length - 1
            if kind == "claim":
                await scenario.claim(name, state="live" if last else "superseded", **fields)
            elif kind == "entity":
                await scenario.entity(name, **fields)
            else:
                await intention(
                    scenario, name, state="open" if last else "superseded", **fields)
        if way == 5:
            cut = await scenario.now()
    things = [name for name in names if name.startswith("entity")]
    for n, (one, other) in enumerate(zip(things, chance.sample(things, len(things)), strict=True)):
        # Only towards a later name, so that none of them goes round.
        if one < other and chance.random() < 0.3:
            await write_edge(scenario, one, other, "merged_into", id=f"merge-{n}",
                             lineage=chance.choice((SPOKEN, SPOKEN, KEPT_BACK)))
    async with scenario.engine.begin() as conn:
        for name in chance.sample(names, 3):
            await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
                unit=UNIT, key_kind="graph", key_value=name))
    moved = 0
    for time in (GraphReadTime(NOW), GraphReadTime(NOW, event_ceiling=half),
                 GraphReadTime(NOW, system_at=cut)):
        async with _reading(scenario, time) as read:
            opened = await read.open_rows(tuple(names), projection="structure")
            roots = {row.graph_id: row for row in opened.values}
            now, unread = await advance_revisions(read, roots)
            assert now == await _step_by_step(read, roots) and not unread, time
            moved += sum(key != row.graph_id for key, row in now.items())
    assert moved > 10
