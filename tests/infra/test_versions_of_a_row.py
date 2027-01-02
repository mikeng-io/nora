"""From any version of a row to its current one, as far as its readers may know."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import ROW, Lineage, message
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_RESTORE_REVOCATION,
)
from nora.memory.adapters.delivery_arbitration import DeliveryReadError, SqlDeliveryHistory
from nora.memory.adapters.query_engine import SqlGraphQueryEngine
from nora.memory.adapters.query_engine_edges import advance_revisions
from nora.memory.adapters.query_engine_entities import versions_of
from nora.memory.adapters.query_engine_refusals import latest_revisions
from nora.memory.adapters.query_engine_rows import GraphReadError
from nora.memory.app.member_reads import Walk
from nora.memory.app.thread_shape import chains_of
from nora.memory.domain.query_engine import (
    REVISIONS_FOLLOWED,
    REVISIONS_UNREAD,
    GraphReadBudget,
    GraphReadTime,
)
from tests.builders import HONG_KONG
from tests.fixtures.graph_query_measurements import _statement_count
from tests.fixtures.revision_bound import follow_at_most
from tests.infra.test_retrieval_scope import AT, DM, READ, ROOM, SPOKEN, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention

NOW = AT + timedelta(days=1)
BUDGET = GraphReadBudget(200, 200, 400, 200, 30)
KEPT_BACK = Lineage.of({ROW: (message(f"signal:{DM}"),)}).to_json()


@asynccontextmanager
async def _reading(scenario, time=None, budget=BUDGET):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = SqlGraphQueryEngine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        zone=HONG_KONG)
    async with engine.open_audience(READ, frozenset(), time or GraphReadTime(NOW), budget) as read:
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


async def test_the_forty_sixth_version_is_found_as_the_next_is(scenario):
    await _chain(scenario, "short", 2)
    await _chain(scenario, "long", 47)
    now, cut, _ = await _now(scenario, "long-46", "long-7", "long-0", "short-1", "short-0")
    assert now == {"long-46": "long-46", "long-7": "long-46", "long-0": "long-46",
                   "short-1": "short-1", "short-0": "short-1"} and not cut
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
    assert (await _now(scenario, "note-0"))[:2] == ({"note-0": "note-1"}, False)


@pytest.mark.parametrize("ends", [{"lineage": KEPT_BACK}, {"asserted_at": NOW}])
async def test_behind_a_version_that_ends_the_way_nothing_exists(scenario, monkeypatch, ends):
    """However long the way goes on behind one kept back, or one of after the clock."""
    for turn in range(7):
        before = {"replaces": f"thing-{turn - 1}"} if turn else {}
        await scenario.entity(f"thing-{turn}", **before, **(ends if turn == 1 else {}))
    follow_at_most(monkeypatch, 3)
    clock = GraphReadTime(NOW, event_ceiling=NOW - timedelta(hours=1))
    async with _reading(scenario, clock) as read:
        found = await read.resolve_rows(("thing-0",))
    assert [row.graph_id for row in found.values] == ["thing-0"] and found.whole, found


async def test_the_merges_behind_one_kept_back_are_not_counted(scenario):
    for name in ("was", "into", *(f"on-{turn}" for turn in range(10))):
        await scenario.entity(name)
    await write_edge(scenario, "was", "into", "merged_into", lineage=KEPT_BACK)
    for turn in range(10):
        await write_edge(scenario, "into", f"on-{turn}", "merged_into", lineage=SPOKEN)
    async with _reading(scenario, budget=replace(BUDGET, edges=8)) as read:
        found = await read.resolve_rows(("was",))
    assert [row.graph_id for row in found.values] == ["was"] and found.whole, found


async def test_merges_one_after_the_other_are_no_more_than_one_at_a_time(scenario):
    for turn in range(9):
        await scenario.entity(f"thing-{turn}")
    for turn in range(8):
        await write_edge(
            scenario, f"thing-{turn}", f"thing-{turn + 1}", "merged_into", lineage=SPOKEN)
    async with _reading(scenario, budget=GraphReadBudget(1, 16, 8, 1, 12)) as read:
        found = await read.resolve_rows(("thing-0",))
    assert [row.graph_id for row in found.values] == ["thing-8"] and found.whole, found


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
    now, cut, looks = await _now(scenario, "one", "beside")
    assert now == {"beside": "beside-now"} and cut and looks < 20
    async with _reading(scenario) as read:
        versions, whole = await versions_of(read, ("one",))
    assert versions == {"one": ["one", "other"]} and whole


@pytest.mark.parametrize("changed", [REVISIONS_FOLLOWED, REVISIONS_FOLLOWED + 1])
async def test_all_who_follow_a_row_stop_at_the_same_number_of_changes(scenario, changed):
    for n in range(changed + 1):
        before = {"replaces": f"plan-{n - 1}"} if n else {}
        await intention(
            scenario, f"plan-{n}", exposure="external", occasion="wake",
            origin_room=f"signal:{ROOM}", state="open" if n == changed else "superseded", **before)
        await scenario.entity(f"thing-{n}", **({"replaces": f"thing-{n - 1}"} if n else {}))
    told, last = {}, f"plan-{changed}"
    async with _reading(scenario) as read:
        told["on"] = (await read.resolve_rows(("plan-0",))).whole
        try:
            told["judged"] = await latest_revisions(read, ("plan-0",)) == {"plan-0": last}
        except GraphReadError:
            told["judged"] = False
        told["notes"] = (await versions_of(read, (f"thing-{changed}",)))[1]
        walk = Walk()
        await chains_of(read, walk, (await read.open_rows((last,))).values)
        told["thread"] = walk.complete
    try:
        told["owed"] = not await SqlDeliveryHistory(scenario.engine).owes_words(UNIT, last, NOW)
    except DeliveryReadError:
        told["owed"] = False
    assert told == dict.fromkeys(told, changed == REVISIONS_FOLLOWED)
