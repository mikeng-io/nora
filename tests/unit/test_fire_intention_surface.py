"""The fire model receives the intention write on its composed occasions."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.tool_deps import (
    MemoryDeps,
    ToolCollaborators,
)
from nora.agent.toolkit.spec import _spec
from nora.app.fire import lost_job_occasion, relay_occasion
from nora.domain.events import Event
from nora.memory.adapters.tools.intentions import _make_graph_commit
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing import FakeAgentRunner
from tests.builders import HONG_KONG
from tests.unit.test_fire_path import (
    MILES,
    _compute_job,
    _fire_path,
    _job_occasion,
    _send_turns,
)
from tests.unit.test_tool_registry import _deliverer, _FakePersons, _FakeStore


@pytest.mark.parametrize("kind", ["compute", "compute_lost", "relay", "other"])
async def test_fire_grants_graph_commit_at_its_occasion(kind, doctrine_store):
    room = Conversation(
        platform="signal", ids=frozenset({"conv-1"}), persons=None,
        label="Fixture", primary_id="conv-1", unit="fixture",
    )
    events = {
        "compute": _job_occasion(),
        "compute_lost": lost_job_occasion(_compute_job()),
        "relay": relay_occasion(
            destination=room, requester=MILES, text="Dinner is at eight.", from_platform="discord",
        ),
        "other": Event(
            kind="other", platform="signal", conversation_id="conv-1", conversation_type="group",
            person_id=MILES.person_id, body="The import finished.", header=lambda *_: "",
        ),
    }
    calls = []
    path = _fire_path(
        doctrine_store=doctrine_store,
        persons=Persons(by_person={MILES.person_id: MILES}, index={}),
        metrics=Metrics(),
        policy=Policy(conversations=(room,), _by_id={("signal", "conv-1"): room}),
        registry=ToolRegistry(
                    zone=HONG_KONG,
                    collaborators=ToolCollaborators(memory=MemoryDeps(intention_admission=object())),
                ),
        runner=FakeAgentRunner(_send_turns("I have the update."), on_call=calls.append),
    )

    assert await path.speak(events[kind]) == "sent"
    (call,) = calls
    tools = {tool.tool_name for tool in call["tools"]}
    assert "message_send" in tools
    assert ("graph_commit" in tools) == (kind in {"compute", "relay"})
    assert not {"note_create", "note_revise"} & tools


def test_fire_intention_opt_in_respects_the_grant_ceiling():
    persons = _FakePersons()
    surface = ToolRegistry(
                zone=HONG_KONG,
                collaborators=ToolCollaborators(memory=MemoryDeps(intention_admission=object())),
            ).surface(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=persons, deliverer=_deliverer(), metrics=Metrics(),
        room=Room(platform="signal", conversation_id="g1", roster_source=None, persons=persons),
        fire_turn=True, commit_intentions=True, grant=frozenset({"message_send"}),
    )

    assert "message_send" in surface.admitted
    assert "graph_commit" not in surface.admitted


class _RegistryWithPrebuiltIntention(ToolRegistry):
    """Exercise the registry ceiling even if a spec reaches it unwired."""

    def specs(self, **bindings):
        prebuilt = _spec("graph_commit", _make_graph_commit(
            SimpleNamespace(intention_admission=None, metrics=bindings["metrics"]),
        ))
        return (*super().specs(**bindings), prebuilt)


@pytest.mark.parametrize(
    "registry_type", [ToolRegistry, _RegistryWithPrebuiltIntention], ids=["normal", "prebuilt"],
)
def test_fire_intention_opt_in_requires_admission(registry_type):
    persons = _FakePersons()
    registry = registry_type(
        zone=HONG_KONG,
        collaborators=ToolCollaborators(memory=MemoryDeps(intention_admission=None)),
    )
    surface = registry.surface(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=persons, deliverer=_deliverer(), metrics=Metrics(),
        room=Room(platform="signal", conversation_id="g1", roster_source=None, persons=persons),
        fire_turn=True, commit_intentions=True,
    )
    assert "message_send" in surface.admitted
    assert "graph_commit" not in surface.admitted
