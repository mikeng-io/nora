"""The threads an MCP client reads, beside those its person's own session is shown
(docs/design/api/clients.md «MCP»)."""

from __future__ import annotations

from nora.memory import OutsideGraph
from nora.memory.domain.threads import thread_address
from tests.infra.test_graph_threads import UNIT, A, B, _Graph, _private, _reads, _shared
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
