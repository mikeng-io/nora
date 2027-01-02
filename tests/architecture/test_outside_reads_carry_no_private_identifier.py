"""Pin the provider-facing tool inventory and measure what reaches its clients."""

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.room import Room
from nora.agent.tool_deps import (
    ComputerDeps,
    ConversationDeps,
    LocationDeps,
    MediaDeps,
    RuntimeDeps,
    SocialWebDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tool_specs
from nora.domain.computer import ComputerToolSettings
from nora.domain.models import PersonRef
from nora.domain.ports import ImageResult, MusicBridges, MusicToolOutcome
from nora.memory import act_event
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.social.app.action_policy import SocialActionResult
from nora.testing import FakeBlobStore, FakeComputerEventStore, FakeSandboxRuntime
from nora.testing.external_files import FakeExternalFilesSource, FakeFile
from nora.testing.records import FakeRecordStore
from tests.builders import HONG_KONG
from tests.unit.test_engagement_egress import PRIVATE, _authority, _show

ROOT = Path(__file__).resolve().parents[2] / "nora"
OUTSIDE = frozenset({
    "computer_import", "file_fetch", "image_create", "social_fetch",
    "social_search", "social_engage", "social_relation", "media_fetch", "place_read",
    "music_play", "route_search", "gif_search", "video_create",
    "web_fetch", "web_search",
})
OUTSIDE_SOURCES = frozenset({
    "external_files", "fetch_source", "geocoder", "giphy_source", "image_generator",
    "music", "route_source", "search_source",
    "social_source", "video", "vision_source",
})
# These resolve configured IDs or serve Nora-owned state.
LOCAL_SOURCES = frozenset({
    "documents", "presence_source", "refresher", "rooms",
})
# These exemptions end if a wired provider starts sending the model argument.
LOCAL_ARGUMENTS = {
    # Fetches an already issued candidate. Deliverer scans the caption.
    "send_media": "giphy_source",
    "location_read": "geocoder",  # An unused collaborator; the person is resolved locally.
    "music_read": "music",
    "music_update": "music",
    "music_cancel": "music",
}


def test_outside_flags_equal_the_reviewed_inventory():
    assert {name for name, tool in NATIVE_TOOLS.items() if tool.outside} == OUTSIDE


def test_outside_provider_reads_require_an_outside_flag():
    from nora.agent.tool_deps import ToolDeps

    assert ToolDeps.declared_field_names() >= OUTSIDE_SOURCES | LOCAL_SOURCES
    assert not OUTSIDE_SOURCES & LOCAL_SOURCES
    found = set()
    missing = set()
    # Aliased reads such as web.py's fetch_client escape this AST rule. OUTSIDE is the binding pin.
    for path in ROOT.rglob("*.py"):
        if "tools" not in path.parts and path.name != "tools.py":
            continue
        for node in ast.parse(path.read_text()).body:
            if not isinstance(node, ast.FunctionDef) or not node.name.startswith("_make_"):
                continue
            name = node.name.removeprefix("_make_")
            if name.startswith("_"):
                continue
            for attr in ast.walk(node):
                if not (
                    isinstance(attr, ast.Attribute) and isinstance(attr.value, ast.Name)
                    and attr.value.id == "deps" and attr.attr in OUTSIDE_SOURCES
                ):
                    continue
                if LOCAL_ARGUMENTS.get(name) == attr.attr:
                    found.add(name)
                elif name not in NATIVE_TOOLS or not NATIVE_TOOLS[name].outside:
                    missing.add((name, attr.attr))
    assert found == LOCAL_ARGUMENTS.keys()
    assert missing == set()


PHONE = f"+1{202}{555}{101:04d}"
FILE_ID = "1SyntheticEgressFile00000"
FILE_URL = f"https://docs.google.com/document/d/{FILE_ID}/edit"
PLACE = "Central Library"
PERSON = PersonRef("test-person", "Juniper")

# A bare name or a non-identifier handle can pass. Name screens follow the content-filter decision.
# The coordinate form of place_read has a separate provenance boundary.
PROBES = {
    "computer_import": ("link", FILE_URL, "files", {}),
    "file_fetch": ("link", FILE_URL, "files", {}),
    "social_fetch": ("link", "https://x.com/example", "social", {}),
    "social_search": ("query", "ferry timetables", "social", {"platform": "x"}),
    "image_create": ("prompt", "A painting of a lighthouse", "generate", {}),
    "media_fetch": ("question", "What colour is the boat?", "files", {"url": FILE_URL}),
    "place_read": ("name", PLACE, "place", {}),
    "music_play": ("query", "Ocean overture", "play", {}),
    "route_search": ("origin", PLACE, "route", {"destination": "Town Hall"}),
    "gif_search": ("query", "a little wave", "gifs", {}),
    "social_engage": ("link", "https://www.instagram.com/p/ABC123/", "engage", {"action": "like"}),
    "social_relation": ("handle", "example", "relation", {"action": "follow"}),
    "video_create": ("prompt", "A boat at sunrise", "video", {}),
    "web_fetch": ("url", "https://example.org/public", "fetch", {}),
    "web_search": ("query", "ferry timetables", "search", {}),
}


def _world(*, content_checks=True):
    files = FakeExternalFilesSource(files={
        FILE_ID: FakeFile("Plan", parts=("A public plan.",), data=b"public plan"),
    })

    def lookup(*args, **kwargs):
        if not (args or kwargs):
            raise TypeError("a provider needs a request")
        return {"status": "nothing_found", "note": "No match in the provider fixture."}

    calls = {
        name: AsyncMock(side_effect=lookup)
        for name in ("fetch", "place", "route", "search", "social")
    }
    calls.update(
        generate=AsyncMock(side_effect=lambda *, prompt, **_: ImageResult(
            "ok", artifact="https://example.org/artifact") if "lighthouse" in prompt
            else ImageResult("nothing_found")),
        gifs=AsyncMock(side_effect=lambda *, query: [] if query else None),
        play=AsyncMock(side_effect=lambda *, query_or_url, **_: MusicToolOutcome(
            "nothing_found" if query_or_url else "unavailable")),
        video=AsyncMock(side_effect=lambda *, request, **_: SimpleNamespace(
            status="unavailable" if request.prompt else "refused", reason="")),
    )

    async def act(*, network, verb, ctx, link=None, handle=None, **_):
        if ctx.caller_id != PERSON.person_id or not (link or handle):
            return SocialActionResult("refused", "caller_not_permitted", network, verb.value)
        return SocialActionResult("nothing_found", "no_such_handle", network, verb.value)

    calls.update(engage=AsyncMock(side_effect=act), relation=AsyncMock(side_effect=act))
    persons = Persons(
        by_person={PERSON.person_id: PERSON},
        index={("discord", "100000000000000001"): PERSON.person_id},
    )
    room = Room(platform="discord", conversation_id="guild/room", roster_source=None,
                persons=persons, tagger=PERSON)
    tools = {
        tool.name: tool.call
        for tool in build_tool_specs(
            deps=ToolDeps(
                zone=HONG_KONG,
                turn=TurnDeps(
                    store=FakeRecordStore(),
                    conversation_id="guild/room",
                    conversation_type="group",
                    persons=persons,
                    deliverer=None,
                    metrics=Metrics(),
                    room=room,
                ),
                collaborators=ToolCollaborators(
                    media=MediaDeps(
                        image_generator=SimpleNamespace(
                            generate=calls["generate"], max_reference_images=0
                        ),
                        video=SimpleNamespace(create=calls["video"]),
                        vision_source=SimpleNamespace(),
                        blob_store=FakeBlobStore(),
                        external_files=files,
                    ),
                    computer=ComputerDeps(
                        computer=FakeSandboxRuntime(),
                        computer_events=FakeComputerEventStore(),
                        computer_settings=ComputerToolSettings(),
                    ),
                    location=LocationDeps(
                        route_source=SimpleNamespace(
                            route=calls["route"],
                            place_read=calls["place"],
                        )
                    ),
                    social_web=SocialWebDeps(
                        fetch_source=SimpleNamespace(fetch=calls["fetch"]),
                        search_source=SimpleNamespace(search=calls["search"]),
                        social_source=SimpleNamespace(read=calls["social"]),
                        social_actions=SimpleNamespace(
                            engage=calls["engage"],
                            relation=calls["relation"],
                            active_networks_for_tier=lambda _tier: ("instagram",),
                        ),
                    ),
                    conversation=ConversationDeps(
                        giphy_source=SimpleNamespace(search=calls["gifs"]),
                        music=MusicBridges(voice=SimpleNamespace(play=calls["play"])),
                    ),
                    runtime=RuntimeDeps(content_checks=content_checks, unit_for=lambda *_: "unit"),
                ),
            ),
        )
    }
    return tools, calls, files


@pytest.mark.parametrize("name", sorted(PROBES))
async def test_provider_tools_refuse_phone_before_the_client(name):
    assert set(PROBES) == OUTSIDE
    tools, calls, files = _world()
    argument, public, backend, kwargs = PROBES[name]

    def count():
        return len(files.calls) if backend == "files" else calls[backend].await_count

    private = f"{public}?private={PHONE}" if public.startswith("https://") else PHONE
    denied = await tools[name](**{argument: private, **kwargs})
    assert denied["status"] in {"refused", "nothing_found", "not_found", "unavailable"}
    assert count() == 0
    await tools[name](**{argument: public, **kwargs})
    assert count() > 0


async def test_an_outside_query_refuses_an_internal_quote():
    tools, calls, _ = _world(content_checks=False)
    with act_event("pass-1", _authority("called")):
        _show()
        assert (await tools["web_search"](query=PRIVATE))["status"] == "nothing_found"
        calls["search"].assert_not_awaited()
        await tools["web_search"](query="ferry timetables")
        calls["search"].assert_awaited_once_with(query="ferry timetables")
