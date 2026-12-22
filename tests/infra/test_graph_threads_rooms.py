"""A thread row reaches a member only when each room it rests on is recorded in full,
`platform:id`, and listed in the unit (cognition/query-engine.md «Authority»).

A views the group room `signal:ROOM`. Beside it sit rooms the policy does not list: the
same id on another platform, a direct chat of A's that is not listed, and a room that was
removed. A's access grants A every one of them, so only the room rule can hide them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from types import MappingProxyType
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.lineage import ROW, Lineage, message
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import EDGE, GRAPH_DEED, REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.memory import GraphReadBudget, GraphReadTime
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.domain.threads import thread_address
from nora.memory.wire import graph_query_engine
from nora.people import ViewerScopes
from nora.persons import Persons
from nora.policy import Conversation, Policy
from tests.infra.managed_member_access import unlink
from tests.infra.test_graph_threads import DM_A, A, B, _dump, _Graph, _reads
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT, Scenario
from tests.infra.test_situation_staleness import intention

LISTED = f"signal:{ROOM}"
DIRECT = f"signal:{DM_A}"
#: An unlisted direct chat whose address A holds.
DM_X = "c0f6a1d2-unlisted-direct"
UNLISTED = {
    "other-platform": f"discord:{ROOM}",
    "unlisted-direct": f"signal:{DM_X}",
    "removed": "signal:retrieval-removed",
}
LATER = GraphReadTime(AT + timedelta(days=1))
BUDGET = GraphReadBudget(anchors=20, candidates=40, revision_hops=4, edges=20, rows=20,
                         seconds=10)


@pytest.fixture
async def scenario(clean_pg_url: str) -> AsyncIterator[Scenario]:
    listed = (
        Conversation("signal", frozenset({ROOM}), frozenset({A, B}), primary_id=ROOM, unit=UNIT,
                     location=True),
        Conversation("signal", frozenset({DM_A}), frozenset({A}), primary_id=DM_A, unit=UNIT),
    )
    policy = Policy(listed, _by_id={(room.platform, room.primary_id): room for room in listed})
    people = {A: PersonRef(A, "A"), B: PersonRef(B, "B")}
    engine = create_sql_engine(clean_pg_url)
    try:
        yield Scenario(engine, Persons(people, {("signal", DM_A): A, ("signal", DM_X): A}),
                       policy)
    finally:
        await engine.dispose()


def _granted(graph: _Graph) -> _Graph:
    """A's access grants every room here, listed or not: the room rule alone decides."""
    pairs = frozenset(
        (platform, ref) for platform, ref in
        (key.split(":", 1) for key in (LISTED, *UNLISTED.values()))
    )
    graph.scopes[A] = ViewerScopes(
        units=frozenset({UNIT}), rooms=pairs, direct_units=frozenset({UNIT}),
        room_units=MappingProxyType(dict.fromkeys(pairs, UNIT)),
    )
    return graph


async def _edge(scenario: Scenario, source: str, target: str, kind: str) -> None:
    await scenario.graph.create(EDGE, {
        "id": f"edge:{kind}:{source}:{target}", "unit": UNIT, "kind": "edge",
        "basis": "computed", "state": "live", "exposure": "external", "writer": "fixture",
        "type": kind, "src_id": source, "dst_id": target, "asserted_at": AT,
    })


async def _deed(scenario: Scenario, graph_id: str, serves: str, room: str) -> None:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=graph_id, unit=UNIT, kind="aggregate", table_name="graph_deed",
        ))
        await conn.execute(sa.insert(GRAPH_DEED).values(
            graph_id=graph_id, unit=UNIT, kind="aggregate", basis="computed", state="live",
            exposure="internal", writer="SqlActStore", identities=[], lineage={},
            origin_room=room, occurred_at=AT, asserted_at=AT, pass_id=f"pass-{graph_id}",
            intention_id=serves, text=f"Called pass {graph_id}: ended answered.",
            outcome="answered",
        ))


def _said_in(*rooms: str) -> Any:
    return Lineage.of({ROW: tuple(message(room) for room in rooms)}).to_json()


async def _plan(scenario: Scenario) -> str:
    """The thread A may see: a plan in the group room resting on its situation."""
    await scenario.claim("situation", part="situation", exposure="external",
                         origin_room=LISTED, lineage=_said_in(LISTED),
                         content={"text": "Dinner on Friday"})
    await intention(scenario, "plan", exposure="external", origin_room=LISTED,
                    content="Plan the dinner", owed_to=A, identities=[A])
    await _edge(scenario, "plan", "situation", "rests_on")
    return thread_address(UNIT, "plan")


async def _rows_in(scenario: Scenario, room: str, tag: str) -> None:
    """A claim, an open and an ended intention, a deed, a location row and an item, all
    said in `room` and joined to the plan."""
    await scenario.claim(f"claim-{tag}", part="situation", exposure="external",
                         origin_room=room, lineage=_said_in(room),
                         content={"text": f"Claim {tag}"})
    await scenario.claim(f"where-{tag}", part="situation", exposure="location",
                         origin_room=room, lineage=_said_in(room),
                         content={"text": f"Location {tag}"})
    await intention(scenario, f"open-{tag}", exposure="external", origin_room=room,
                    content=f"Open {tag}", owed_to=A, identities=[A])
    await intention(scenario, f"child-{tag}", exposure="external", origin_room=room,
                    content=f"Child {tag}")
    await intention(scenario, f"ended-{tag}", exposure="external", origin_room=room,
                    content=f"Ended {tag}", state="ended", ending="achieved",
                    ended_at=AT + timedelta(hours=1))
    await _deed(scenario, f"deed-{tag}", "plan", room)
    await scenario.item(f"item-{tag}", f"Item {tag}", room=room.split(":", 1)[1],
                        origin_room=room, exposure="external", at=AT + timedelta(minutes=5))
    for kind, source, target in (
        ("rests_on", "plan", f"claim-{tag}"), ("rests_on", "plan", f"where-{tag}"),
        ("serves", f"child-{tag}", "plan"), ("serves", f"ended-{tag}", "plan"),
    ):
        await _edge(scenario, source, target, kind)


async def _views(scenario: Scenario, address: str) -> tuple[str, str]:
    reads = _reads(_granted(_Graph(scenario)))
    return (_dump(await reads.list_threads(A, unit=UNIT)),
            _dump(await reads.get_thread(A, thread_id=address), detail=True))


@pytest.mark.parametrize("where", sorted(UNLISTED))
async def test_rows_of_a_room_the_unit_does_not_list_change_no_byte(scenario, where):
    address = await _plan(scenario)
    before = await _views(scenario, address)
    await _rows_in(scenario, UNLISTED[where], "hidden")
    assert await _views(scenario, address) == before
    assert "hidden" not in "".join(before)


async def test_the_same_rows_in_the_listed_room_show_to_its_viewer(scenario):
    address = await _plan(scenario)
    await _rows_in(scenario, LISTED, "shown")
    reads = _reads(_granted(_Graph(scenario)))
    listed = (await reads.list_threads(A, unit=UNIT)).payload
    assert "Open shown" in [thread.text for thread in listed.items]
    thread = (await reads.get_thread(A, thread_id=address)).payload
    assert sorted(row.text for row in thread.rests_on) == [
        "Claim shown", "Dinner on Friday", "Location shown"]
    assert [step.text for step in thread.next] == ["Child shown"]
    assert sorted(part.text for part in thread.happened) == [
        "Called pass deed-shown: ended answered.", "Ended shown"]
    situation = next(row for row in thread.rests_on if row.text == "Dinner on Friday")
    assert situation.items_since == 1


@pytest.mark.parametrize(("origin", "lineage", "shown"), [
    (LISTED, _said_in(LISTED), True),
    (ROOM, _said_in(LISTED), False),
    (LISTED, _said_in(LISTED, ROOM), False),
], ids=["full", "bare-origin", "bare-lineage-entry"])
async def test_one_bare_room_anywhere_in_a_row_refuses_it(scenario, origin, lineage, shown):
    address = await _plan(scenario)
    await scenario.claim("told", part="situation", exposure="external", origin_room=origin,
                         lineage=lineage, content={"text": "Told in the group"})
    await _edge(scenario, "plan", "told", "rests_on")
    thread = (await _reads(_granted(_Graph(scenario))).get_thread(
        A, thread_id=address)).payload
    assert ("Told in the group" in [row.text for row in thread.rests_on]) is shown


async def test_a_file_backed_access_is_refused(scenario):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    engine = graph_query_engine(
        scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
        viewer_access=_granted(_Graph(scenario)).ask,
    )
    with pytest.raises(RetrievalUnavailableError, match="member_access_unavailable"):
        async with engine.open_member(UNIT, A, LATER, BUDGET):
            pytest.fail("a file-backed access opened a member read")


async def test_after_an_unlink_nobody_sees_the_direct_thread(scenario):
    await intention(scenario, "mine", exposure="external", origin_room=DIRECT,
                    content="A's own errand", owed_to=A, identities=[A])
    graph = _granted(_Graph(scenario))
    graph.scopes[B] = graph.scopes[A]
    reads = _reads(graph)

    async def texts(viewer: str) -> list[str]:
        return [t.text for t in (await reads.list_threads(viewer, unit=UNIT)).payload.items]

    assert await texts(A) == ["A's own errand"]
    assert await texts(B) == []
    await unlink(graph.bindings, "signal", DM_A)
    assert await texts(A) == []
    assert await texts(B) == []
