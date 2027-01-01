"""What another person's direct room or an internal row holds never crowds a member's read.

Each read caps the rows it examines before a clearance admits them; a cap filled by rows
the viewer could never be shown would make their own read partial or push out their rows.
A matter that does reach a bound costs only itself.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.domain.api import NamedRoom, ReadOutcome
from nora.domain.identity import room_handle
from nora.infra.sql.cognitive_graph_schema import EDGE, GRAPH_DEED, REGISTRY
from nora.memory.app.threads import THREAD_BUDGET
from nora.memory.domain.query_engine import GraphReadTime
from nora.memory.domain.threads import thread_address
from tests.fixtures.revision_bound import follow_at_most
from tests.infra.test_graph_threads import (
    DM_A,
    DM_B,
    GROUP_KEY,
    A,
    B,
    _Graph,
    _reads,
    _shared,
    said_in,
)
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_graph_threads import world as world
from tests.infra.test_retrieval_scope import AT, OTHER_ROOM, ROOM, UNIT
from tests.infra.test_situation_staleness import intention


async def _deeds(scenario, serves: str, rooms: list[tuple[str, str]]) -> None:
    async with scenario.engine.begin() as conn:
        for index, (graph_id, room) in enumerate(rooms):
            at = AT + timedelta(minutes=index)
            await conn.execute(sa.insert(REGISTRY).values(
                id=graph_id, unit=UNIT, kind="aggregate", table_name="graph_deed",
            ))
            await conn.execute(sa.insert(GRAPH_DEED).values(
                graph_id=graph_id, unit=UNIT, kind="aggregate", basis="computed",
                state="live", exposure="internal", writer="SqlActStore", identities=[],
                lineage={}, origin_room=room, occurred_at=at, asserted_at=at,
                pass_id=f"pass-{graph_id}", intention_id=serves,
                text=f"Called pass {graph_id}: ended answered.", outcome="answered",
            ))


async def test_deeds_in_another_persons_direct_room_never_crowd_out_the_viewers(world, scenario):
    plan = await world.intention(ROOM, content="Shared plan")
    await _deeds(scenario, plan, [("deed:mine", GROUP_KEY)] + [
        (f"deed:b:{index:04d}", said_in(DM_B)) for index in range(THREAD_BUDGET.candidates + 1)
    ])
    result = await _reads(_Graph(scenario)).get_thread(A, thread_id=thread_address(UNIT, plan))
    assert result.outcome is ReadOutcome.OK and result.complete
    assert [deed.text for deed in result.payload.happened] == [
        "Called pass deed:mine: ended answered."]


async def test_a_list_asks_for_what_it_needs_once(world, scenario):
    await _shared(world)
    reads, asked = _reads(_Graph(scenario)), []

    def _statement(_conn, _cursor, statement, *_):
        asked.append(statement)

    sa.event.listen(scenario.engine.sync_engine, "before_cursor_execute", _statement)
    try:
        assert (await reads.list_threads(A, unit=UNIT)).payload.items
    finally:
        sa.event.remove(scenario.engine.sync_engine, "before_cursor_execute", _statement)
    assert len(asked) <= 23, [one[:60] for one in asked]


async def test_a_deed_told_of_a_matter_is_still_no_row_to_open(world, scenario):
    plan = await world.intention(ROOM, content="Shared plan")
    await _deeds(scenario, plan, [("deed:mine", GROUP_KEY)])
    async with _Graph(scenario).engine.open_member(
        UNIT, A, GraphReadTime(datetime.now(UTC)), THREAD_BUDGET,
    ) as read:
        assert (await read.open_rows(("deed:mine",))).values == ()
        for _ in range(2):
            [told] = (await read.deed_accounts((plan,))).values
            assert told.outcome == "answered"
            assert (await read.open_rows(("deed:mine",))).values == ()


async def test_internal_intentions_never_crowd_out_a_members_anchors(world, scenario):
    for index in range(THREAD_BUDGET.candidates + 1):
        await intention(scenario, f"a-internal:{index:04d}", origin_room=GROUP_KEY,
                        exposure="internal")
    mine = await world.intention(ROOM, content="Mine to see")
    page = (await _reads(_Graph(scenario)).list_threads(A, unit=UNIT)).payload
    assert [t.id for t in page.items] == [thread_address(UNIT, mine)] and page.complete


async def test_an_address_with_a_nul_or_padding_is_nothing_found_alike(world, scenario):
    plan = await world.intention(ROOM, content="Plain plan")
    reads = _reads(_Graph(scenario))
    for unit, anchor in ((UNIT, f"{plan}\x00"), (f"{UNIT}\x00", plan), (f" {UNIT}", plan),
                         (UNIT, f"{plan} ")):
        result = await reads.get_thread(A, thread_id=thread_address(unit, anchor))
        assert result.outcome is ReadOutcome.NOTHING_FOUND, (unit, anchor)


async def test_a_viewer_without_direct_never_has_their_own_direct_room_crowd_them(
    world, scenario,
):
    for index in range(THREAD_BUDGET.candidates + 1):
        await intention(scenario, f"a-direct:{index:04d}", origin_room=said_in(DM_A),
                        exposure="external", owed_to=A, identities=[A])
    mine = await world.intention(ROOM, content="Group errand")
    graph = _Graph(scenario)
    graph.scopes[A] = replace(graph.scopes[A], direct_units=frozenset())
    page = (await _reads(graph).list_threads(A, unit=UNIT)).payload
    assert [t.id for t in page.items] == [thread_address(UNIT, mine)] and page.complete


async def test_a_thread_names_its_room_only_to_who_may_view_it(world, scenario):
    said = await world.message("msg-hidden", "Hidden plans", room=OTHER_ROOM, person=B)
    await world.situation("Hidden plans", OTHER_ROOM, (said,))
    await world.situation("Open plans", ROOM, (await world.message("msg-open", "Open plans"),))
    mine = await world.message("msg-direct", "My plans", room=DM_A)
    await world.situation("My plans", DM_A, (mine,))
    # The rooms list gives each of these rooms by another id than the one its rows were said in.
    reads = _reads(_Graph(scenario), primary_room=lambda _platform, room: f"listed-{room}")
    seen = {who: {t.text: t.room for t in (await reads.list_threads(who, unit=UNIT)).payload.items}
            for who in (A, B)}
    assert seen[A]["Open plans"] == NamedRoom(
        room_handle(f"signal:listed-{ROOM}"), "Friday crew")
    assert seen[A]["My plans"] is None
    assert seen[B]["Hidden plans"] == NamedRoom(
        room_handle(f"signal:listed-{OTHER_ROOM}"), "Hidden room")
    assert "Hidden plans" not in seen[A]


async def _revised(world, text: str, times: int) -> tuple[str, str]:
    first = latest = await world.intention(ROOM, content=text)
    for index in range(times):
        latest = await world.intention(ROOM, op="revise", base=latest, content=f"{text} {index}")
    return first, latest


async def test_an_anchor_past_the_revision_bound_is_unavailable_never_absent(
        world, scenario, monkeypatch):
    follow_at_most(monkeypatch, 2)
    first, _ = await _revised(world, "Long plan", 3)
    result = await _reads(_Graph(scenario)).get_thread(A, thread_id=thread_address(UNIT, first))
    assert result.outcome is ReadOutcome.UNAVAILABLE


async def test_a_thread_whose_shape_a_bound_stopped_is_unavailable(
        world, scenario, monkeypatch):
    follow_at_most(monkeypatch, 2)
    parent, _ = await _revised(world, "Parent plan", 3)
    child = await world.intention(ROOM, content="Child step", serves=[parent])
    result = await _reads(_Graph(scenario)).get_thread(A, thread_id=thread_address(UNIT, child))
    assert result.outcome is ReadOutcome.UNAVAILABLE


async def test_a_matter_past_a_bound_takes_nothing_from_the_threads_beside_it(
        world, scenario, monkeypatch):
    follow_at_most(monkeypatch, 2)
    deep, _ = await _revised(world, "Deep plan", 3)
    await world.intention(ROOM, content="Deep step", serves=[deep])
    plan = await world.intention(ROOM, content="Plain plan")
    step = await world.intention(ROOM, content="Plain step", serves=[plan])
    ids = tuple(thread_address(UNIT, key) for key in (deep, plan, step))
    reads = _reads(_Graph(scenario))

    listed = (await reads.list_threads(A, unit=UNIT)).payload
    named = (await reads.name_threads(A, unit=UNIT, ids=ids)).payload

    # The plain step still belongs to its plan, and the plan still has its name.
    assert "Plain plan" in {t.text for t in listed.items} and not listed.complete
    assert "Plain step" not in {t.text for t in listed.items}
    assert {key: thread.text for key, thread in named.items()} == {ids[1]: "Plain plan"}


async def test_a_busy_matter_loses_only_its_own_name(world, scenario):
    busy = await world.intention(ROOM, content="Busy plan")
    quiet = [await world.intention(ROOM, content=f"Quiet plan {n}") for n in range(3)]
    now = datetime.now(UTC)
    # More lines than one read of the graph's edges takes, all of them on one matter.
    for index in range(min(THREAD_BUDGET.anchors, THREAD_BUDGET.edges) + 1):
        await intention(scenario, f"step:{index:04d}", origin_room=f"signal:{ROOM}",
                        exposure="external", owed_to=A, identities=[A])
        await scenario.graph.create(EDGE, {
            "id": f"edge:step:{index:04d}", "unit": UNIT, "kind": "edge", "basis": "computed",
            "state": "live", "exposure": "external", "writer": "fixture", "type": "serves",
            "src_id": f"step:{index:04d}", "dst_id": busy, "asserted_at": now})
    ids = tuple(thread_address(UNIT, key) for key in (quiet[0], busy, *quiet[1:]))

    read = await _reads(_Graph(scenario)).name_threads(A, unit=UNIT, ids=ids)

    assert {thread.text for thread in read.payload.values()} == {
        f"Quiet plan {n}" for n in range(3)}


async def test_a_detail_a_bound_stopped_says_it_is_incomplete(world, scenario, monkeypatch):
    follow_at_most(monkeypatch, 2)
    # From the newest revision the walk back over earlier ones stops at its hop bound.
    _, latest = await _revised(world, "Long plan", 3)
    reads = _reads(_Graph(scenario))
    result = await reads.get_thread(A, thread_id=thread_address(UNIT, latest))
    assert result.outcome is ReadOutcome.OK and not result.complete


@pytest.mark.parametrize("room", [ROOM, DM_B])
async def test_a_version_before_all_that_are_followed_is_told_only_to_who_may_see_it(
    world, scenario, monkeypatch, room,
):
    follow_at_most(monkeypatch, 2)
    for turn in range(4):
        await intention(
            scenario, f"plan-{turn}", origin_room=said_in(DM_B if turn == 0 else ROOM)
            if room == DM_B else GROUP_KEY, exposure="external", owed_to=A, identities=[A],
            **({"replaces": f"plan-{turn - 1}"} if turn else {}),
            state="open" if turn == 3 else "superseded")
    result = await _reads(_Graph(scenario)).get_thread(A, thread_id=thread_address(UNIT, "plan-3"))
    assert result.outcome is ReadOutcome.OK and result.complete is (room == DM_B)


async def test_a_step_on_the_first_version_of_a_plan_is_in_its_thread_however_often_it_changed(
    world, scenario,
):
    latest = await world.intention(ROOM, content="Long plan")
    await world.intention(ROOM, content="First step", serves=[latest])
    for turn in range(65):
        latest = await world.intention(ROOM, op="revise", base=latest, content=f"Long plan {turn}")
    result = await _reads(_Graph(scenario)).get_thread(A, thread_id=thread_address(UNIT, latest))
    assert result.complete and [step.text for step in result.payload.next] == ["First step"]
