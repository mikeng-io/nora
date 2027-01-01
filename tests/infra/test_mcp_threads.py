"""The threads an MCP client reads, beside those its person's own session is shown
(docs/design/api/clients.md «MCP»)."""

from __future__ import annotations

from datetime import UTC, datetime

from nora.memory import OutsideGraph
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.memory.domain.threads import thread_address
from tests.infra.test_graph_threads import ROOM, UNIT, A, B, _Graph, _private, _reads, _shared
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_graph_threads import world as world


async def test_an_mcp_client_is_told_of_no_deed_and_of_nothing_that_has_ended(world, scenario):
    keys = await _shared(world)
    await _private(world, keys["revised"])
    graph = _Graph(scenario)
    address = thread_address(UNIT, keys["revised"])
    for viewer in (A, B):  # The private chat is B's own.
        outside = _reads(graph, engine=OutsideGraph(graph.engine))
        thread = (await outside.get_thread(viewer, thread_id=address)).payload
        assert thread.text == "Plan the dinner for four"
        assert thread.happened == () and thread.changed_by is None
        assert [step.text for step in thread.next] == ["Book a table"]
        assert [row.id for row in thread.rests_on] == [keys["situation"]]
        listed = await outside.list_threads(viewer, unit=UNIT)
        assert [t.id for t in listed.payload.items] == [address]
        own = (await _reads(graph).get_thread(viewer, thread_id=address)).payload
        assert len(own.happened) >= 2


async def test_an_mcp_client_is_not_told_that_there_are_more_deeds_than_were_read(world, scenario):
    keys = await _shared(world)
    for made in ("pass-one-more", "pass-another"):
        await world.deed(ROOM, keys["revised"], made)
    graph, now = _Graph(scenario).engine, datetime.now(UTC)
    budget = GraphReadBudget(anchors=4, candidates=1, revision_hops=4, edges=8, rows=8, seconds=60)
    read = {}
    for name, engine in (("own", graph), ("outside", OutsideGraph(graph))):
        async with engine.open_member(UNIT, A, GraphReadTime(now), budget) as member:
            read[name] = await member.deed_accounts((keys["revised"],))
    assert (read["own"].reasons, len(read["own"].values)) == (("range_candidates",), 1)
    assert (read["outside"].reasons, read["outside"].values) == ((), ())
