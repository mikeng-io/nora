"""The live social pair keeps routing, authority and custody keyed by network."""

import logging
from datetime import UTC, datetime

import pytest

from nora.agent.guards import ToolCallLog
from nora.agent.registry import ToolRegistry
from nora.infra.social import SocialRouter
from nora.obs.metrics import Metrics
from nora.testing import FakeSocialProvider, FakeToolCallLogStore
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


async def test_social_search_reports_unsupported_networks_and_result_kinds():
    backend = FakeSocialProvider({("linkedin", "search"): {"status": "ok", "accounts": []}})
    tools = {s.name: s.call for s in _specs(SocialRouter(default=backend))}
    search = tools["social_search"]
    assert (await search(platform="unsupported", query="Taylor Example"))["status"] == "unavailable"
    assert (
        await search(
            platform="linkedin",
            query="Taylor Example",
            kind="posts",
        )
    )["status"] == "unavailable"
    assert backend.calls == []
    assert (
        await search(
            platform="linkedin",
            query="Taylor Example",
            kind="accounts",
        )
    )["status"] == "ok"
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
        cacheable=ToolRegistry().cacheable_tools(),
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
    description = ToolRegistry()._descriptions()[tool]
    assert set(description.lower().split()).isdisjoint({"instagram", "x", "linkedin", "threads"})


def test_wired_social_descriptions_name_only_connected_networks_within_ceilings():
    from types import SimpleNamespace

    import tiktoken

    from nora.agent.registry import _opening
    from nora.infra.social.router import EXCEPTION_ROUTES, SocialRouter
    from nora.testing.fakes import FakeSocialProvider

    enc = tiktoken.get_encoding("cl100k_base")
    fake = FakeSocialProvider()
    subjects = SimpleNamespace(
        igids_for=lambda **_: (), is_tier_zero=lambda **_: False, person_for_igid=lambda **_: None,
    )
    x_only = ToolRegistry(social=SocialRouter(default=fake, linkedin_enabled=False))._descriptions()
    for name in ("social_fetch", "social_search"):
        opening = _opening(x_only[name])
        assert "X" in opening
        assert "LinkedIn" not in opening and "Instagram" not in opening

    all_three = ToolRegistry(social=SocialRouter(
        default=fake,
        exceptions=dict.fromkeys(EXCEPTION_ROUTES, fake),
        subjects=subjects,
        linkedin_enabled=True,
    ))._descriptions()
    for name in ("social_fetch", "social_search"):
        opening = _opening(all_three[name])
        for label in ("X", "LinkedIn", "Instagram"):
            assert label in opening, (name, opening)
        assert len(enc.encode(f"- {name} — {opening}")) <= 40, (name, opening)
        assert len(enc.encode(all_three[name])) <= 320, name
