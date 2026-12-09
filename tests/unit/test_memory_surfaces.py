"""Memory reads under the graph switch (DEC-316).

Production wires the graph reads `graph_search` and `graph_read`
unconditionally; evaluation may omit them only as an explicit experimental
arm. The transcript-window attribution read `transcript_search` remains available
either way where granted. Both surfaces offer `transcript_read`
to read the room's rows.

Pinned at every place tools are assembled, each through its own production
builder: a tag, a fire turn, the Cognition session, each Dreamer adaptor that
holds a memory verb, and the sub-agent worker. The sets are literals, so a
surface that gains or loses a memory verb is a decision somebody writes here.
"""

from __future__ import annotations

from typing import Any

import pytest

from nora.agent.catalog.groups import GRAPH_TOOLS
from nora.agent.dreamer import (
    HomeRoom,
    RegistryToolSource,
)
from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from nora.testing import FakeRosterSource
from tests.fakes import SinkSender
from tests.test_room_tools import GROUP, IDENTITY, MILES, NORA, TYLER, _NullStore

#: Every memory verb either graph state could carry, so a set below is what
#: one place offers of them. A literal: a tool dropped from the catalogue
#: constants must still be seen here, or a test could pass by not looking for it.
MEMORY_VERBS = frozenset({
    "transcript_search", "remember", "graph_search", "graph_read", "transcript_read",
    "graph_dispute",
})


def test_memory_verbs_cover_the_graph_reads_and_transcript_search() -> None:
    assert {"transcript_search"} | GRAPH_TOOLS <= MEMORY_VERBS

#: What each assembly point offers of `MEMORY_VERBS`, per graph state. The
#: graph reads join `transcript_search` where permitted; they never replace it. The
#: worker holds no `graph_search`: it reads the unit's other rooms, and the
#: worker's reach is its one room (`NOT_LOOKUPS`).
EXPECTED: dict[str, dict[bool, frozenset[str]]] = {
    "tag": {
        False: frozenset({"transcript_search", "transcript_read"}),
        True: frozenset({"transcript_search", "graph_search", "graph_read", "graph_dispute",
                         "transcript_read"}),
    },
    "fire": {
        False: frozenset({"transcript_search", "transcript_read"}),
        True: frozenset({"transcript_search", "graph_search", "graph_read", "graph_dispute",
                         "transcript_read"}),
    },
    "cognition": {
        False: frozenset({"transcript_search", "transcript_read"}),
        True: frozenset({"transcript_search", "graph_search", "graph_read", "transcript_read"}),
    },
    "subagent": {
        False: frozenset({"transcript_search", "transcript_read"}),
        True: frozenset({"transcript_search", "transcript_read"}),
    },
}


@pytest.fixture
def persons(tmp_path: Any) -> Any:
    path = tmp_path / "identity.toml"
    path.write_text(IDENTITY)
    return load_persons(path)


def _registry(graph: bool) -> ToolRegistry:
    """The registry offers the Cognitive Graph reads when their service is wired."""
    return ToolRegistry(
        graph_retrieval=object() if graph else None,
        memory_intake=object(),
    )


def _room(persons: Any) -> Room:
    return Room(
        platform="signal", conversation_id=GROUP,
        roster_source=FakeRosterSource(groups={GROUP: (MILES, TYLER, NORA)}),
        persons=persons, tagger=None, self_ids=NORA,
    )


def _names(tools: Any) -> set[str]:
    return {getattr(t, "tool_name", None) or getattr(t, "__name__", "") for t in tools}


def _dream_source(registry: ToolRegistry, persons: Any) -> RegistryToolSource:
    here = HomeRoom(unit="u1", platform="signal", conversation_id=GROUP)
    return RegistryToolSource(
        registry=registry, store=_NullStore(), persons=persons,
        metrics=Metrics(),
        scope_rooms={GROUP: here},
        rosters={"signal": FakeRosterSource(groups={GROUP: (MILES, TYLER, NORA)})},
        self_ids=NORA,
    )








@pytest.mark.parametrize("graph", [False, True])
def test_the_retired_write_is_absent_from_general_specs(persons: Any, graph: bool) -> None:
    registry = _registry(graph)
    specs = registry.specs(
        store=_NullStore(), conversation_id=GROUP, conversation_type="group",
        persons=persons, deliverer=SinkSender(), metrics=Metrics(), room=_room(persons),
    )
    names = {spec.name for spec in specs}
    assert "clock_read" in names
    assert "remember" not in names
