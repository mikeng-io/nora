"""A stored room reference reaches a member only when it names one room known in the unit.

Bare conversation ids are stored without their platform. A's group room and A's own
direct room share their bare ids with rooms on another platform that A may not view.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from types import MappingProxyType

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED, REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.memory import GraphReadTime
from nora.memory.app.threads import THREAD_BUDGET
from nora.memory.wire import graph_query_engine
from nora.people import ViewerScopes
from nora.persons import Persons
from nora.policy import Conversation, Policy
from tests.infra.test_graph_threads import DM_A, A, B
from tests.infra.test_retrieval_scope import AT, ROOM, UNIT, Scenario
from tests.infra.test_situation_staleness import intention

LATER = GraphReadTime(AT + timedelta(days=1))


async def _a(viewer: str) -> ViewerScopes:
    return ViewerScopes(
        units=frozenset({UNIT}), rooms=frozenset({("signal", ROOM)}),
        direct_units=frozenset({UNIT}), room_units=MappingProxyType({("signal", ROOM): UNIT}),
    )


@pytest.fixture(params=["shared ids", "unique ids"])
async def rooms(request, clean_pg_url: str) -> AsyncIterator[tuple[Scenario, bool]]:
    """A's rooms, and with `shared ids` a hidden room on another platform for each."""
    shared = request.param == "shared ids"
    entries = [("signal", ROOM, frozenset({A, B}), True), ("signal", DM_A, frozenset({A}), False)]
    if shared:
        entries += [("discord", ROOM, frozenset({B}), False),
                    ("discord", DM_A, frozenset({B}), False)]
    listed = tuple(
        Conversation(platform, frozenset({key}), persons, primary_id=key, unit=UNIT,
                     location=location)
        for platform, key, persons, location in entries
    )
    policy = Policy(listed, _by_id={(room.platform, room.primary_id): room for room in listed})
    people = {A: PersonRef(A, "A"), B: PersonRef(B, "B")}
    engine = create_sql_engine(clean_pg_url)
    try:
        yield Scenario(engine, Persons(people, {("signal", DM_A): A}), policy), shared
    finally:
        await engine.dispose()


def _engine(scenario: Scenario):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    return graph_query_engine(scenario.engine, access, lineage, viewer_access=_a)


async def _deed(scenario: Scenario, graph_id: str, serves: str) -> None:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=graph_id, unit=UNIT, kind="aggregate", table_name="graph_deed",
        ))
        await conn.execute(sa.insert(GRAPH_DEED).values(
            graph_id=graph_id, unit=UNIT, kind="aggregate", basis="computed", state="live",
            exposure="internal", writer="SqlActStore", identities=[], lineage={},
            origin_room=ROOM, occurred_at=AT, asserted_at=AT, pass_id=f"pass-{graph_id}",
            intention_id=serves, text="Called pass: ended answered.", outcome="answered",
        ))


async def test_a_bare_room_id_two_platforms_share_reaches_no_member(rooms):
    scenario, shared = rooms
    await intention(scenario, "plan", exposure="external", origin_room=ROOM)
    await intention(scenario, "mine", exposure="external", origin_room=DM_A)
    await scenario.claim("where", part="situation", exposure="location", origin_room=ROOM,
                         lineage=[], content={"text": "B is at the clinic"})
    await _deed(scenario, "deed", "plan")
    async with _engine(scenario).open_member(UNIT, A, LATER, THREAD_BUDGET) as read:
        opened = await read.open_rows(("plan", "mine", "where"))
        told = await read.deed_accounts(("plan",))
        anchors = await read.anchor_candidates()
    assert opened.status == told.status == anchors.status == "ok"
    expected = () if shared else ("plan", "mine", "where")
    assert tuple(row.graph_id for row in opened.values) == expected
    assert sorted(row.graph_id for row in anchors.values) == sorted(expected)
    assert [account.intention for account in told.values] == ([] if shared else ["plan"])
