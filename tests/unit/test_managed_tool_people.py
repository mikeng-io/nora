"""Tools that need a person's accounts or names read them from the managed identity service:
its synchronous people view holds nobody."""

from __future__ import annotations

import pytest

from nora.access import EmptyPersons, SocialPreferenceUnavailableError
from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.tool_deps import (
    ConversationDeps,
    LocationDeps,
    RuntimeDeps,
    ToolCollaborators,
)
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.models import PersonRef
from nora.domain.ports import MusicBridges
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.test_routes import _RecordingClient
from tests.unit.test_music_agent_tools import _FakeGroup
from tests.unit.test_scoped_engagement_names import _managed

PERSON, ACCOUNT = "generated-person", "100000000000000170"


async def _tools(platform: str, collaborators: ToolCollaborators | None = None):
    bindings, access = _managed()
    await bindings.register(
        person=ManagedPerson(PERSON, PersonLifecycle.ACTIVE, display_name="Juniper"),
        account=ManagedAccount("generated-account", PERSON, "discord",
                               frozenset({Identifier("discord", "user_id", ACCOUNT)}),
                               AccountState.BOUND))
    await access.refresh_aliases(ttl_seconds=0)
    room = Room(platform=platform, conversation_id="g1/c1", roster_source=None, access=access,
                tagger=PersonRef(PERSON, "Juniper"))
    return {s.name: s.call for s in ToolRegistry(zone=HONG_KONG, collaborators=collaborators).specs(
        store=None, conversation_id="g1/c1", conversation_type="group",
        persons=access.persons_view(), deliverer=None, metrics=Metrics(), room=room)}


async def test_music_starts_for_a_managed_person_in_a_discord_voice_channel():
    voice = _FakeGroup()
    tools = await _tools(
        "discord",
        ToolCollaborators(conversation=ConversationDeps(music=MusicBridges(voice=voice))),
    )
    assert (await tools["music_play"](query="generated song"))["status"] == "ok"
    ((_, asked),) = voice.calls
    assert asked["sender_ids"] == frozenset({ACCOUNT})


async def test_a_managed_persons_name_is_never_sent_to_a_route_lookup():
    source = _RecordingClient()
    tools = await _tools(
        "signal",
        ToolCollaborators(
            location=LocationDeps(route_source=source),
            runtime=RuntimeDeps(content_checks=True),
        ),
    )
    result = await tools["route_search"](origin="Juniper Cafe", destination="Library")
    assert result["status"] == "refused" and source.calls == []


def test_the_empty_view_never_says_that_nobody_is_off():
    with pytest.raises(SocialPreferenceUnavailableError):
        EmptyPersons().social_off_ids()
    assert EmptyPersons().social_off_ids(["generated"]) == frozenset({"generated"})
