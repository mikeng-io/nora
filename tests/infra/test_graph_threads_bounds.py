"""What another person's direct room or an internal row holds never crowds a member's read.

Each read caps the rows it examines before the member rule admits them; a cap filled by rows
the viewer could never be shown would make their own read partial or push out their rows.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import sqlalchemy as sa

from nora.domain.api import NamedRoom, ReadOutcome
from nora.domain.identity import room_handle
from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED, REGISTRY
from nora.memory.app.threads import THREAD_BUDGET
from nora.memory.domain.threads import thread_address
from tests.infra.test_graph_threads import DM_A, DM_B, GROUP_KEY, A, B, _Graph, _reads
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
        (f"deed:b:{index:04d}", f"signal:{DM_B}") for index in range(THREAD_BUDGET.candidates + 1)
    ])
    result = await _reads(_Graph(scenario)).get_thread(A, thread_id=thread_address(UNIT, plan))
    assert result.outcome is ReadOutcome.OK and result.complete
    assert [deed.text for deed in result.payload.happened] == [
        "Called pass deed:mine: ended answered."]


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
        await intention(scenario, f"a-direct:{index:04d}", origin_room=f"signal:{DM_A}",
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
