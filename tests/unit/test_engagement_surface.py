"""The engagement graph surface is the same for resident and deferred tools."""


import pytest
from strands import Agent

from nora.agent.catalog.groups import LOADER_TOOL
from nora.agent.dreamer import RegistryToolSource
from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.surface import load_onto
from nora.agent.tool_deps import (
    MediaDeps,
    MemoryDeps,
    RuntimeDeps,
    ToolCollaborators,
)
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.unit.test_tool_registry import _deliverer, _FakePersons, _FakeStore

FIRE = frozenset(
    {
        "math_run",
        "file_fetch",
        "image_create",
        "member_list",
        "social_fetch",
        "social_search",
        "graph_commit",
        "transcript_read",
        "member_search",
        "media_fetch",
        "media_search",
        "message_send",
        "poll_create",
        "graph_read",
        "graph_search",
        "clock_read",
        "activity_read", "activity_query",
        "place_read",
        "room_list",
        "route_search",
        "routine_read",
        "place_list",
        "gif_search",
        "version_list",
        "version_read",
        "web_fetch",
        "web_search",
        "location_query",
        "location_read",
        "transcript_search",
    }
)
CALLED = FIRE | {
    "member_update", "subagent_create", "subagent_list", "subagent_read",
    "subagent_cancel", "video_create",
}


def _registry():
    return ToolRegistry(
        zone=HONG_KONG,
        collaborators=ToolCollaborators(
            media=MediaDeps(video=object()),
            memory=MemoryDeps(engagement_graph_retrieval=object(), intention_admission=object()),
            runtime=RuntimeDeps(subagent=object()),
        ),
    )


def _surface(**kwargs):
    return _registry().surface(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(),
        metrics=Metrics(), room=Room(platform="signal", conversation_id="g1",
                                     roster_source=None, persons=_FakePersons()),
        engagement=True, **kwargs,
    )


@pytest.mark.parametrize("fire,expected", [(False, CALLED), (True, FIRE)])
@pytest.mark.parametrize("defer", [False, True])
def test_the_graph_surface_has_the_pinned_tools(fire, expected, defer):
    surface = _surface(fire_turn=fire, defer=defer)
    assert surface.admitted == expected
    names = {t.tool_name for t in surface.tools}
    assert names | surface.shelf.names() == expected | ({LOADER_TOOL} if defer else set())
    assert "graph_commit" in surface.resident


@pytest.mark.parametrize("fire", [False, True])
def test_the_graph_dispute_verb_is_offered_on_a_called_pass_with_its_intake(fire):
    assert "graph_dispute" not in _surface(fire_turn=fire).admitted
    wired = ToolRegistry(
        zone=HONG_KONG,
        collaborators=ToolCollaborators(
            memory=MemoryDeps(
                engagement_graph_retrieval=object(),
                intention_admission=object(),
                memory_intake=object(),
            ),
        ),
    )
    assert (
        "graph_dispute"
        in wired.surface(
            store=_FakeStore(),
            conversation_id="g1",
            conversation_type="group",
            persons=_FakePersons(),
            deliverer=_deliverer(),
            metrics=Metrics(),
            room=Room(
                platform="signal", conversation_id="g1", roster_source=None, persons=_FakePersons()
            ),
            engagement=True,
            fire_turn=fire,
        ).admitted
    ) is not fire


@pytest.mark.parametrize("fire", [False, True])
def test_tool_load_cannot_reach_any_retired_tool(fire):
    surface = _surface(fire_turn=fire, defer=True)
    agent = Agent(tools=surface.tools)
    names = sorted({
        "checkpoint_update", "memo_read", "note_read", "note_search",
        "recall_lookups", "standing_read",
    })
    for i in range(0, len(names), 4):
        asked = names[i:i + 4]
        result = load_onto(agent, surface.shelf, asked)
        assert result["status"] == "nothing_found"
        assert result["unknown"] == asked
    assert load_onto(agent, surface.shelf, ["graph_read"])["loaded"] == ["graph_read"]


@pytest.mark.parametrize("fire", [False, True])
def test_transcript_search_remains_loadable_on_the_engagement_surface(fire):
    """The attribution read is not a legacy store read: the engagement surface
    keeps it available where granted."""
    surface = _surface(fire_turn=fire, defer=True)
    agent = Agent(tools=surface.tools)
    assert "transcript_search" in surface.admitted
    assert load_onto(agent, surface.shelf, ["transcript_search"])["loaded"] == ["transcript_search"]


def test_dreamers_read_only_grant_keeps_its_legacy_sources():
    source = RegistryToolSource(
        registry=_registry(), store=_FakeStore(), persons=_FakePersons(),
        metrics=Metrics(),
    )
    expected = {"transcript_read"}
    built = source.build(key="g1", adaptor="fixture", names=frozenset(expected | {"message_send"}))
    assert {t.tool_name for t in built} == expected
