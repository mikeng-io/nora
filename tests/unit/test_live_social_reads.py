"""The live social pair keeps routing, authority and custody keyed by network."""

import inspect
import logging
from datetime import UTC, datetime

import pytest

from nora.agent.guards import ToolCallLog
from nora.agent.registry import ToolRegistry
from nora.agent.tool_deps import (
    SocialWebDeps,
    ToolCollaborators,
)
from nora.infra.social import SocialRouter
from nora.obs.metrics import Metrics
from nora.testing import FakeSocialProvider, FakeToolCallLogStore
from tests.builders import HONG_KONG
from tests.test_guards_tool_call_log import _Event, _wrapped
from tests.unit.test_x_tools import _specs


async def test_search_limits_are_independent_of_network_and_fetch():
    backend = FakeSocialProvider(
        {
            ("linkedin", "search"): {"status": "ok", "accounts": []},
            ("linkedin", "profile"): {"status": "ok", "bio": "A profile"},
            ("x", "search"): {"status": "ok", "posts": []},
        }
    )
    tools = {s.name: s.call for s in _specs(SocialRouter(default=backend))}
    search = tools["social_search"]
    for query in ("Taylor Example", "Taylor Example Studio"):
        assert (await search(platform="linkedin", query=query))["status"] == "ok"
    spent = await search(platform="linkedin", query="Third Example")
    assert spent["status"] == "unavailable" and "limit" in spent["note"]
    queries = ("ferry timetables", "harbour ferries", "ferry delays", "weekend sailings")
    for query in queries:
        assert (await search(platform="x", query=query))["status"] == "ok"
    assert (await search(platform="x", query="extra sailing"))["status"] == "unavailable"
    fetched = await tools["social_fetch"](link="https://linkedin.com/in/synth-example/")
    assert fetched["status"] == "ok"
    assert [call[:3] for call in backend.calls] == [
        ("linkedin", "search", "Taylor Example"),
        ("linkedin", "search", "Taylor Example Studio"),
        *(("x", "search", query) for query in queries),
        ("linkedin", "profile", "synth-example"),
    ]


async def test_social_search_reports_unsupported_networks_and_takes_no_kind():
    """Each network searches one kind, so there is no `kind` to get wrong."""
    backend = FakeSocialProvider({("linkedin", "search"): {"status": "ok", "accounts": []}})
    tools = {s.name: s.call for s in _specs(SocialRouter(default=backend))}
    search = tools["social_search"]
    assert "kind" not in inspect.signature(search).parameters
    assert (await search(platform="unsupported", query="Taylor Example"))["status"] == "unavailable"
    assert backend.calls == []
    assert (await search(platform="linkedin", query="Taylor Example"))["status"] == "ok"
    assert len(backend.calls) == 1


@pytest.mark.parametrize(("link", "platform"), [
    ("https://x.com/synth_example", "x"),
    ("https://www.linkedin.com/in/synth-example/", "linkedin"),
    ("https://www.instagram.com/synth.example/", "instagram"),
])
async def test_fetch_outage_logs_the_link_owner(link, platform, caplog):
    tools = {s.name: s.call for s in _specs(None)}
    with caplog.at_level(logging.INFO, logger="nora.tools"):
        result = await tools["social_fetch"](platform="unconnected", link=link)
    assert result["status"] == "unavailable"
    outcomes = [
        (rec.platform, rec.status) for rec in caplog.records
        if getattr(rec, "tool", None) == "social_fetch"
    ]
    assert outcomes == [(platform, "unavailable")]


async def test_live_cache_follows_the_resolved_network():
    store = FakeToolCallLogStore()
    hook = ToolCallLog(
        conversation_id="synth-room",
        conversation_type="group",
        tag_id="synth-tag",
        cacheable=ToolRegistry(zone=HONG_KONG).cacheable_tools(),
        store=store,
        metrics=Metrics(),
    )
    pinned = (
        ("social_fetch", {"link": "https://x.com/synth_example"}, True),
        ("social_fetch", {"platform": "x", "url": "https://instagram.com/synth.example/"}, False),
        (
            "social_fetch",
            {
                "platform": "x",
                "link": "https://instagram.com/stories/synth.example/",
                "url": " ",
            },
            False,
        ),
        ("social_fetch", {"link": "https://linkedin.com/in/synth-example/"}, False),
        ("social_search", {"platform": "x", "query": "ferry timetables"}, True),
        ("social_search", {"platform": "linkedin", "query": "Taylor Example"}, False),
        ("social_search", {"platform": "instagram", "query": "Taylor Example"}, False),
    )
    for name, arguments, _ in pinned:
        await hook._after_tool_async(
            _Event(
                tool_use={"name": name, "input": arguments},
                result=_wrapped({"status": "ok"}),
            )
        )
    rows = await store.recent(
        conversation_id="synth-room",
        since=datetime(2020, 1, 1, tzinfo=UTC),
        limit=10,
    )
    assert [(row.tool_name, row.tool_input) for row in reversed(rows)] == [
        (name, args) for name, args, cacheable in pinned if cacheable
    ]


@pytest.mark.parametrize("tool", ["social_fetch", "social_search", "social_read"])
def test_static_social_descriptions_are_platform_agnostic(tool):
    description = ToolRegistry(zone=HONG_KONG)._descriptions()[tool]
    assert set(description.lower().split()).isdisjoint({"instagram", "x", "linkedin", "threads"})


def test_wired_social_descriptions_name_only_connected_networks_within_ceilings():
    from types import SimpleNamespace

    import tiktoken

    from nora.agent.registry import _opening
    from nora.infra.social.router import EXCEPTION_ROUTES, SocialRouter
    from nora.testing.social import FakeSocialProvider

    enc = tiktoken.get_encoding("cl100k_base")
    fake = FakeSocialProvider()
    subjects = SimpleNamespace(
        igids_for=lambda **_: (),
        is_tier_zero=lambda **_: False,
        person_for_igid=lambda **_: None,
    )
    x_only = ToolRegistry(
        zone=HONG_KONG,
        collaborators=ToolCollaborators(
            social_web=SocialWebDeps(
                social_source=SocialRouter(default=fake, linkedin_enabled=False)
            ),
        ),
    )._descriptions()
    for name in ("social_fetch", "social_search"):
        opening = _opening(x_only[name])
        assert "X" in opening
        assert "LinkedIn" not in opening and "Instagram" not in opening
    assert "X posts" in _opening(x_only["social_search"])

    all_three = ToolRegistry(
        zone=HONG_KONG,
        collaborators=ToolCollaborators(
            social_web=SocialWebDeps(
                social_source=SocialRouter(
                    default=fake,
                    exceptions=dict.fromkeys(EXCEPTION_ROUTES, fake),
                    subjects=subjects,
                    linkedin_enabled=True,
                )
            ),
        ),
    )._descriptions()
    for name in ("social_fetch", "social_search"):
        opening = _opening(all_three[name])
        for label in ("X", "LinkedIn", "Instagram"):
            assert label in opening, (name, opening)
        assert "social_read" not in all_three[name]
        assert len(enc.encode(f"- {name} — {opening}")) <= 40, (name, opening)
        assert len(enc.encode(all_three[name])) <= 320, name
    search_opening = _opening(all_three["social_search"])
    for each in ("X posts", "LinkedIn accounts", "Instagram accounts"):
        assert each in search_opening, search_opening
    assert "ambiguous" not in all_three["social_search"]


async def test_unit_wake_routes_social_fetch_by_room_with_shared_budget(tmp_path):
    import asyncio
    import json

    from nora.agent.dreamer import RegistryToolSource
    from nora.app.composition_readers import scope_home_rooms
    from nora.app.wake_lookups import WakeLookups, same_from_any_room
    from nora.domain.identity import room_handle
    from nora.infra.social.policy import NETWORK_READ_POLICY
    from nora.infra.social.router import EXCEPTION_ROUTES, SocialRouter
    from nora.infra.social.subjects import PersonsSubjectIndex
    from nora.memory import PassScope, ReadingRoom
    from nora.obs.metrics import Metrics
    from nora.persons import load_persons
    from nora.policy import Conversation, Policy
    from nora.testing.records import FakeRecordStore, FakeRosterSource
    from nora.testing.social import FakeSocialProvider

    assert "social_fetch" not in same_from_any_room()
    assert "social_search" in same_from_any_room()

    u_first = "11111111-1111-4111-8111-111111111111"
    u_second = "22222222-2222-4222-8222-222222222222"
    identity = tmp_path / "identity.toml"
    identity.write_text(
        f"""
[persons.p_first]
name = "First"
[[persons.p_first.signal]]
uuid = "{u_first}"
[[persons.p_first.instagram]]
username = "first.user"
igid = "9000001"

[persons.p_second]
name = "Second"
[[persons.p_second.signal]]
uuid = "{u_second}"
[[persons.p_second.instagram]]
username = "second.user"
igid = "9000002"
""",
        encoding="utf-8",
    )
    persons = load_persons(identity)
    first_room = Conversation(
        platform="signal", ids=frozenset({"room-a"}), primary_id="room-a", label="room-a",
        unit="u1", persons=frozenset({"p_first"}),
    )
    second_room = Conversation(
        platform="signal", ids=frozenset({"room-b"}), primary_id="room-b", label="room-b",
        unit="u1", persons=frozenset({"p_second"}),
    )
    policy = Policy(conversations=(first_room, second_room))
    provider = FakeSocialProvider(
        answers={("instagram", "profile"): {"status": "ok", "text": "generated profile"}},
        serves=frozenset(EXCEPTION_ROUTES),
    )
    router = SocialRouter(
        default=provider,
        exceptions=dict.fromkeys(EXCEPTION_ROUTES, provider),
        subjects=PersonsSubjectIndex(persons, policy),
        accounts=provider,
    )
    registry = ToolRegistry(
                zone=HONG_KONG,
                collaborators=ToolCollaborators(social_web=SocialWebDeps(social_source=router)),
            )

    source = RegistryToolSource(
        registry=registry, store=FakeRecordStore(), persons=persons, metrics=Metrics(),
        scope_rooms=scope_home_rooms(policy),
        rosters={"signal": FakeRosterSource(groups={
            "room-a": (frozenset({u_first}),),
            "room-b": (frozenset({u_second}),),
        })},
    )
    label_a = room_handle("signal:room-a")
    label_b = room_handle("signal:room-b")
    rooms = {label_a: first_room, label_b: second_room}
    bound = {
        tool.tool_name: tool
        for tool in await WakeLookups(
            source, lambda _unit: asyncio.sleep(0, dict(sorted(rooms.items()))),
        ).bind(PassScope(ReadingRoom("", "", expected_unit="u1", whole_unit=True), "u1"),
               datetime(2026, 6, 1, tzinfo=UTC))
    }
    schema = bound["social_fetch"].tool_spec["inputSchema"]["json"]
    assert schema["properties"]["room"]["enum"] == sorted((label_a, label_b))
    assert "room" in schema["required"]

    async def call(room_label: str, person_name: str) -> dict:
        use = {
            "toolUseId": f"u-{room_label}-{person_name}",
            "name": "social_fetch",
            "input": {
                "platform": "instagram", "person": person_name, "what": "profile",
                "room": room_label,
            },
        }
        events = [event async for event in bound["social_fetch"].stream(use, {})]
        result = events[-1].get("toolResult") or events[-1]["tool_result"]
        return json.loads(result["content"][0]["text"])

    first_ok = await call(label_a, "First")
    second_ok = await call(label_b, "Second")
    cross_room = await call(label_a, "Second")
    assert first_ok["status"] == "ok" and first_ok["person"] == "First"
    assert second_ok["status"] == "ok" and second_ok["person"] == "Second"
    assert cross_room["status"] == "nothing_found"

    # Shared aggregate cap holds across rooms (already spent 3 calls above).
    ig_cap = NETWORK_READ_POLICY["instagram"][0]
    for _ in range(ig_cap - 3):
        res = await call(label_a, "First")
        assert res["status"] == "ok"
    over = await call(label_b, "Second")
    assert over["status"] == "unavailable" and "limit" in over["note"].lower()
