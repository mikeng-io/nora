from __future__ import annotations

from typing import Any

from nora.agent import factory
from nora.agent.catalog.groups import (
    CARD_TOOLS,
    GRAPH_TOOLS,
    LOADER_TOOL,
    NATIVE_TOOL_BUDGETS,
    SOCIAL_ACTION_TOOLS,
    SUBAGENT_TOOLS,
    VIDEO_TOOLS,
)
from nora.agent.guards import ReplyGuard
from nora.agent.mcp import McpToolGroup
from nora.agent.registry import ToolRegistry, aggregate_budgeted_tools
from nora.agent.room import Room
from nora.agent.tool_deps import (
    ComputerDeps,
    ConversationDeps,
    MemoryDeps,
    SocialWebDeps,
    ToolCollaborators,
)
from nora.domain.ports import MusicBridges
from nora.obs.metrics import Metrics
from nora.testing import FakeBrowserRunner, FakeComputerSessionStore, FakeSandboxRuntime
from tests.builders import HONG_KONG
from tests.unit.test_tool_registry import (
    _DOCUMENTS,
    _GRAPH_PROFILES,
    _SOCIAL_ITEMS,
    ACT_VERBS,
    READ_ONLY,
    ROOT,
    _BudgetTestEnvelope,
    _built_tools,
    _deliverer,
    _FakePersons,
    _FakeStore,
    _mcp_groups,
    _room,
    _SpyMcpTool,
)


def test_the_registry_exposes_every_declared_tool():
    tools = _built_tools(
        ToolRegistry(
            zone=HONG_KONG,
            collaborators=ToolCollaborators(
                computer=ComputerDeps(
                    computer=FakeSandboxRuntime(),
                    browser=FakeBrowserRunner(),
                    computer_admission=object(),
                    browser_manager=object(),
                    computer_sessions=FakeComputerSessionStore(),
                ),
                memory=MemoryDeps(profile_reader=_GRAPH_PROFILES),
                social_web=SocialWebDeps(social_items=_SOCIAL_ITEMS),
                conversation=ConversationDeps(documents=_DOCUMENTS),
            ),
        ),
        dream_adaptor="",
    )
    assert {t.tool_name for t in tools} == {
        # Verbatim attribution over recorded history.
        "transcript_search",
        "clock_read",
        "transcript_read",
        "message_send",
        "poll_create",
        "gif_search",
        # which rooms this group has, and what is
        # said in one of them.
        "room_list",
        "member_list",
        "member_search",
        "member_update",
        "math_run",
        "route_search",
        "place_read",
        "place_list",
        "location_read",
        # `location_query` reads derived location history (where someone HAS BEEN). `place_read`,
        # not it, resolves coordinates to street addresses, and routes are screened against what
        # that disclosed.
        "location_query",
        # the Tier 4 forecast behind location_query's own guard.
        "routine_read",
        # the LIVE digital-activity tool (who is
        # online / playing / in voice right now), used by the proactive decide turn.
        "activity_read",
        "activity_query",
        "media_fetch",
        # a shared file link, read as text.
        "file_fetch",
        "image_create",
        "media_search",
        "web_search",
        "web_fetch",
        "social_fetch",
        "social_search",
        # Discord-only music.
        "music_play",
        "music_cancel",
        "music_update",
        "music_read",
        # Nora's computer ().
        "computer_run",
        "computer_read",
        "computer_write",
        "computer_edit",
        "computer_export",
        "computer_import",
        "computer_session_list",
        # a whole browser task: a page that needs clicking, choosing or searching.
        "web_browse",
        # the scoped pair: a picture of a task's own tab; a queued or
        # running task stopped.
        "computer_capture",
        "computer_cancel",
        # a document is published to the web app, read back to edit.
        "document_publish",
        "document_read",
        "document_set_status",
        # Subagent tools are tag-turn only.
        # : what she is running, and what was in an earlier version.
        "version_list",
        "version_read",
    }

def test_non_discord_catalog_omits_music_tools():
    """Where no group's list is served a non-Discord room has no player, so it is never shown
    the music verbs, which would cost prompt tokens and only answer unavailable."""
    registry = ToolRegistry(zone=HONG_KONG)
    signal_room = Room(
        platform="signal", conversation_id="g1", roster_source=None,
        persons=_FakePersons(),
    )
    music = {"music_play", "music_cancel", "music_update",
             "music_read"}
    signal = registry.surface(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(),
        metrics=Metrics(), room=signal_room,
    )
    assert not {t.tool_name for t in signal.tools} & music
    # The catalogue is derived from the SAME admitted set, so it cannot
    # advertise a tool this room cannot load.
    assert not signal.admitted & music
    discord = registry.surface(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(),
        metrics=Metrics(), room=_room(),
    )
    assert music <= {t.tool_name for t in discord.tools}
    assert music <= discord.admitted
    served = ToolRegistry(
                zone=HONG_KONG,
                collaborators=ToolCollaborators(conversation=ConversationDeps(music=MusicBridges(group=object()))),
            ).surface(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(),
        metrics=Metrics(), room=signal_room,
    )
    assert music <= {t.tool_name for t in served.tools}

def test_budgets_match_todays_table():
    assert dict(ToolRegistry(zone=HONG_KONG).budgets()) == {
        "tool_load": 6,
        "transcript_search": 8,
        "clock_read": 8, "transcript_read": 8,
        "message_send": 6, "gif_search": 2,
        "room_list": 4,
        "poll_list": 2, "poll_read": 4, "observation_query": 2,
        # One poll, with one corrected try; a vote, then one change of mind.
        "poll_create": 2, "poll_vote": 2,
        "member_list": 2, "member_search": 8, "member_update": 8,
        # One call covers the sender; the second is a retry.
        "recognition_cancel": 2,
        "graph_search": 16,
        "graph_read": 16,
        "graph_commit": 8,
        "computer_run": 24, "computer_read": 16, "computer_write": 16,
        "computer_edit": 16,
        "computer_export": 6, "computer_import": 6,
        "computer_session_list": 4,
        "web_browse": 4,
        "computer_capture": 4, "computer_cancel": 4,
        "document_publish": 12, "document_read": 4, "document_list": 4, "document_revise": 4,
        "document_set_status": 4,
        "subagent_create": 4, "subagent_list": 2, "subagent_read": 4, "subagent_cancel": 2,
        "checkpoint_update": 2,
        "math_run": 16,
        "route_search": 16,
        "place_read": 8,
        "place_list": 2,
        "location_read": 16,
        "location_query": 16,
        "routine_read": 16,
        "activity_read": 8,
        "activity_query": 8,
        "skills": 4,
        "media_fetch": 16,
        "file_fetch": 8,
        "image_create": 4,
        "video_create": 4,
        "media_search": 4,
        "web_search": 8,
        "web_fetch": 10,
        "social_fetch": 14,
        "social_search": 10,
        "social_engage": 4,
        "social_relation": 4,
        "music_play": 4, "music_cancel": 4, "music_update": 4, "music_read": 4,
        "version_list": 2, "version_read": 4,
        "graph_dispute": 2,
        "social_read": 6,
    }


def test_math_run_is_not_terminal_and_ends_no_turn():
    """`terminal` truncates a turn when it is wrong, and arithmetic is mid-answer: she works a total
    out and still has to say it. `time_shiftable` is meaningless here: unlike `clock_read`, `1485/7`
    does not depend on when it is asked."""
    assert ToolRegistry(zone=HONG_KONG).terminal_tools() == frozenset(
        {"message_send", "poll_create"}
    )

def test_budgets_do_not_require_runtime_dependencies():
    """`budgets()` is what `ReplyGuard` is constructed with, at a point in the
    pipeline before any tag-specific collaborator (store, deliverer, ...)
    exists — it must not need them."""
    assert ToolRegistry(zone=HONG_KONG).budgets()

def test_specs_carry_the_same_budgets_as_budgets():
    from nora.agent.catalog.entries import NATIVE_TOOLS

    registry = ToolRegistry(zone=HONG_KONG)
    specs = registry.specs(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(),
        # The DECLARED surface — see `_built_tools`.
        metrics=Metrics(), room=_room(), dream_adaptor="proactive",
    )
    # Every BUILT spec's budget matches `budgets`, a superset that also carries the plugin-provided
    # `skills` budget (admitted but not built), so compare against the non-plugin budgets.
    # No Cognitive Graph reader or active intention surface is wired here.
    non_plugin_budgets = {
        name: spec.budget for name, spec in NATIVE_TOOLS.items()
        if not spec.per_pass and name not in {*GRAPH_TOOLS, "graph_commit"}
    }
    assert {s.name: s.budget for s in specs} == non_plugin_budgets

def test_adapting_produces_objects_the_agent_factory_accepts():
    client = factory.create_client(base_url="http://localhost:20128/v1", api_key="test-key")
    model = factory.create_model_provider(
        model="deepseek-v4-flash",
        max_tokens=400,
        temperature=0.7,
        client=client,
    )
    tools = _built_tools(
        ToolRegistry(
            zone=HONG_KONG,
            collaborators=ToolCollaborators(
                computer=ComputerDeps(
                    computer=FakeSandboxRuntime(),
                    browser=FakeBrowserRunner(),
                    computer_admission=object(),
                    browser_manager=object(),
                    computer_sessions=FakeComputerSessionStore(),
                ),
                memory=MemoryDeps(profile_reader=_GRAPH_PROFILES),
                social_web=SocialWebDeps(social_items=_SOCIAL_ITEMS),
                conversation=ConversationDeps(documents=_DOCUMENTS),
            ),
        ),
        dream_adaptor="",
    )
    agent = factory.create_agent(
        model=model,
        system_prompt="p",
        tools=tools,
        pre_fill=[],
        guard=ReplyGuard(
            conversation_id="g1",
            budgets=ToolRegistry(zone=HONG_KONG).budgets(),
            terminal=ToolRegistry(zone=HONG_KONG).terminal_tools(),
            metrics=Metrics(),
        ),
        trace_attributes={},
        retry=factory.build_retry_policy(timeout_seconds=30.0),
    )
    # The registry BUILDS exactly its native tools: `tool_names` excludes plugin-provided `skills`
    # (no `skills_dir`); `tool_load` is offered only for a nonempty shelf and `build` never defers.
    # Called turns exclude dreamer-only and worker-only tools, plus unwired optional subsystems.
    assert set(agent.tool_names) == (
        set(ToolRegistry(zone=HONG_KONG).tool_names())
        - {
            LOADER_TOOL,
            *SOCIAL_ACTION_TOOLS,
            *SUBAGENT_TOOLS,
            *VIDEO_TOOLS,
            "checkpoint_update",
            *CARD_TOOLS,
            *GRAPH_TOOLS,
            "graph_commit",
            "poll_list",
            "poll_read",
            "poll_vote",
            "observation_query",
            "document_list",
            "document_revise",
            "social_read",
            "recognition_cancel",
        }
    )
    assert set(agent.tool_names) == set(NATIVE_TOOL_BUDGETS) - {
        "skills",
        LOADER_TOOL,
        *SOCIAL_ACTION_TOOLS,
        *SUBAGENT_TOOLS,
        *VIDEO_TOOLS,
        "checkpoint_update",
        *CARD_TOOLS,
        *GRAPH_TOOLS,
        "graph_commit",
        "poll_list",
        "poll_read",
        "poll_vote",
        "observation_query",
        "document_list",
        "document_revise",
        "social_read",
        "recognition_cancel",
    }
    assert "skills" in NATIVE_TOOL_BUDGETS

def test_every_tool_declares_whether_it_can_be_asked_about_another_moment():
    """The field is three-valued: `None` means the tool has no time
    dimension, `False` means live-only, `True` means it takes a target time.
    `None` is a real answer rather than an omission, so what a test can hold is
    that the SPEC carries the table's value — `_spec()` silently dropping the
    field would give every tool the dataclass default, and a live-only tool
    quietly declaring it never goes stale is the failure worth catching."""
    from nora.agent.catalog.entries import NATIVE_TOOLS
    registry = ToolRegistry(zone=HONG_KONG)
    specs = registry.specs(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(),
        # The DECLARED surface — see `_built_tools`.
        metrics=Metrics(), room=_room(), dream_adaptor="proactive",
    )
    assert {s.name: s.time_shiftable for s in specs} == {
        name: spec.time_shiftable
        for name, spec in NATIVE_TOOLS.items()
        if not spec.per_pass  # `skills` is not built as a spec ()
        # the Honcho memory surface: no index wired ()
        and name not in {*GRAPH_TOOLS, "graph_commit"}
    }
    assert {s.time_shiftable for s in specs} <= {None, False, True}

def test_web_search_prefers_scoped_sources():
    description = " ".join(ToolRegistry(zone=HONG_KONG)._descriptions()["web_search"].split())
    assert "no other tool covers it" in description
    assert "Other tools come first" in description

def test_the_closed_world_clause_lives_in_doctrine_not_a_generated_block(): #
    """Pin the capability and completion limits in the room doctrine."""
    law = " ".join(
        (ROOT / "nora" / "doctrine" / "rooms" / "constraints.md").read_text().split()
    )
    assert "Never offer, promise or volunteer an action that your tools and skills do not " \
           "give you" in law
    assert "A missing exchange tells you nothing about your settings" in law
    assert (
        "For actions beyond your capabilities, say what they must do themselves "
        "and help with what you have."
    ) in law
    assert "Never say you have done something that no tool call of yours did" in law
    conduct = (ROOT / "nora" / "doctrine" / "rooms" / "conduct.md").read_text()
    assert "The tool schemas are everything you can do" not in conduct
    assert "no following up later" not in law

def test_conduct_keeps_unfinished_work_open_after_partial_delivery_or_a_blocker():
    conduct = " ".join(
        (ROOT / "nora" / "doctrine" / "rooms" / "conduct.md").read_text().split()
    )
    assert (
        "When reporting partial delivery or a blocker, name the agreed parts still "
        "unfinished and keep them open."
    ) in conduct

def test_the_closed_world_clause_forbids_offers_not_ignorance():
    """It must not collide with the rule beside it. She may always say she
    cannot find something out — `constraints.md` and `rooms/constraints.md` both
    insist on it — so the ban is on PROMISED ACTS. Both rules are in the same
    file now, so this reads them side by side: the offer ban speaks of actions
    only, and the could-not-check rule is still there and still says to say it."""
    text = (ROOT / "nora" / "doctrine" / "rooms" / "constraints.md").read_text()
    paragraphs = [" ".join(p.split()) for p in text.split("\n\n")]
    offer = [p for p in paragraphs if p.startswith("Never offer, promise or volunteer an action")]
    broken = "When it comes back broken, say you could not check"
    could_not_check = [p for p in paragraphs if broken in p]
    assert len(offer) == 1 and len(could_not_check) == 1
    # The ban is on acts she has no tool for, never on saying what she could not find out.
    assert "an action" in offer[0]
    for word in ("could not check", "do not know", "find out", "我唔知", "我查唔到"):
        assert word not in offer[0], word
    # And the honesty rule does not turn into an offer to act.
    for word in ("offer", "promise", "volunteer"):
        assert word not in could_not_check[0], word
    constraints = (ROOT / "nora" / "doctrine" / "core" / "constraints.md").read_text()
    assert "Honest uncertainty is a real answer" in " ".join(constraints.split())
    assert "Distinguish not knowing from being unable to check" in text

def test_the_confusable_retrieval_tools_all_declare_a_source_tier():
    """The taxonomy must stay COMPLETE over the tools routing actually confuses —
    a new local tool added untagged would silently sit outside the priority. Pins
    the tier of each tool in the seed confusability clusters."""
    from nora.agent.catalog.entries import NATIVE_TOOLS
    expected = {
        "route_search": "confirmed",
        "place_read": "confirmed", "location_read": "confirmed",
        "place_list": "remembered", "web_search": "web", "web_fetch": "web",
        "social_fetch": "web", "social_search": "web",
    }
    for name, tier in expected.items():
        assert NATIVE_TOOLS[name].source_tier == tier, name

def test_skills_is_budgeted_so_r7_admits_it_but_the_registry_does_not_build_it():
    """The `skills` activation tool is registered by `AgentSkills` (`nora.agent.factory`),
    not by `build_tool_specs`."""
    registry = ToolRegistry(zone=HONG_KONG)
    # Admitted by .
    assert "skills" in registry.budgets()
    assert registry.budgets()["skills"] == 4
    # Not built, not advertised, not in the catalogue gate.
    built = {t.tool_name for t in _built_tools(registry)}
    assert "skills" not in built
    assert "skills" not in registry.tool_names()
    # Neither terminal nor live-only — the honest fields.
    assert "skills" not in registry.terminal_tools()

def test_skills_declares_terminal_false_and_no_time_dimension():
    from nora.agent.catalog.entries import NATIVE_TOOLS
    spec = NATIVE_TOOLS["skills"]
    assert spec.per_pass is True
    assert spec.terminal is False
    assert spec.time_shiftable is None

def test_budgets_excludes_mcp_tools_not_in_allowed_mcp():
    """The default budget surface excludes tools from unauthorized MCP servers."""
    registry = ToolRegistry(zone=HONG_KONG, mcp_tools=_mcp_groups())
    budgets = registry.budgets()
    assert "demo_server_status" not in budgets
    assert "demo_weekly" not in budgets
    # native budgets are untouched
    assert budgets["clock_read"] == 8

def test_budgets_includes_mcp_tools_only_for_allowed_servers():
    registry = ToolRegistry(zone=HONG_KONG, mcp_tools=_mcp_groups())
    budgets = registry.budgets(allowed_mcp=frozenset({"demo"}))
    assert budgets["demo_server_status"] == 5
    assert budgets["demo_weekly"] == 5
    # native budgets are untouched
    assert budgets["clock_read"] == 8

def test_unauthorized_conversations_veto_message_never_names_mcp_tools():
    """ReplyGuard's unknown-tool veto leaves unauthorized tool names private."""
    registry = ToolRegistry(zone=HONG_KONG, mcp_tools=_mcp_groups())
    budgets = registry.budgets()  # allowed_mcp defaults empty: unauthorized
    guard = ReplyGuard(
        conversation_id="g1", budgets=budgets, terminal=registry.terminal_tools(),
        metrics=Metrics(),
    )
    message = guard.evaluate("totally_made_up_tool", {})
    assert message is not None
    assert "demo_server_status" not in message
    assert "demo_weekly" not in message

async def test_a_servers_aggregate_budget_refuses_the_call_past_it_spread_over_its_tools():
    """Aikido 8765_44785: the server-wide budget was the per-tool budget copied onto each tool,
    so calls spread over two tools could exceed it. With budget 2 the third call is refused
    though its own tool is within its budget, and the refused call never runs."""
    ran: list[str] = []
    group = McpToolGroup(budget=2, tools=(
        _SpyMcpTool("demo_server_status", ran), _SpyMcpTool("demo_weekly", ran),
    ))
    first, second = aggregate_budgeted_tools(group, _BudgetTestEnvelope())

    async def call(tool: Any, ref: str) -> list[Any]:
        return [e async for e in tool.stream({"toolUseId": ref, "input": {}}, {})]

    assert await call(first, "r1") == [{"ok": "demo_server_status"}]
    assert await call(second, "r2") == [{"ok": "demo_weekly"}]
    refused = await call(first, "r3")
    assert refused[0].tool_result["status"] == "error"
    assert ran == ["r1", "r2"]

async def test_the_built_surface_gates_a_servers_tools_on_its_aggregate_budget():
    """The same budget, reached the way a turn reaches it: `build` hands the model the
    server's tools, and calls through those handed-over tools are counted together."""
    ran: list[str] = []
    registry = ToolRegistry(
        zone=HONG_KONG,
        mcp_act_envelope=_BudgetTestEnvelope(),
        mcp_tools={"demo": McpToolGroup(budget=1, tools=(
            _SpyMcpTool("demo_server_status", ran), _SpyMcpTool("demo_weekly", ran),
        ))},
    )
    tools = {t.tool_name: t for t in registry.build(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(),
        metrics=Metrics(), room=_room(), allowed_mcp=frozenset({"demo"}),
    ) if t.tool_name.startswith("demo_")}
    assert set(tools) == {"demo_server_status", "demo_weekly"}
    first = [e async for e in tools["demo_server_status"].stream({"toolUseId": "a"}, {})]
    second = [e async for e in tools["demo_weekly"].stream({"toolUseId": "b"}, {})]
    assert first == [{"ok": "demo_server_status"}]
    assert second[0].tool_result["status"] == "error" and ran == ["a"]

def test_registry_derivations_are_unaffected_by_mcp_tools():
    plain = ToolRegistry(zone=HONG_KONG)
    with_mcp = ToolRegistry(zone=HONG_KONG, mcp_tools=_mcp_groups())
    assert with_mcp.tool_names() == plain.tool_names()
    assert with_mcp.terminal_tools() == plain.terminal_tools()

def test_build_omits_mcp_tools_when_allowed_mcp_is_empty():
    tools = _built_tools(ToolRegistry(zone=HONG_KONG, mcp_tools=_mcp_groups()))
    names = {t.tool_name for t in tools}
    assert "demo_server_status" not in names
    assert "demo_weekly" not in names

def test_build_includes_only_the_allowed_mcp_servers_tools():
    registry = ToolRegistry(zone=HONG_KONG, mcp_tools=_mcp_groups())
    tools = registry.build(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(),
        metrics=Metrics(), room=_room(), allowed_mcp=frozenset({"demo"}),
    )
    names = {t.tool_name for t in tools}
    assert {"demo_server_status", "demo_weekly"} <= names

def test_a_budget_override_moves_exactly_the_named_tool():
    """The number lives with the tool: `[llm.budgets]` states a delta and `budgets()` resolves
    it, so the advertised cap derives from the resolved value and an override cannot leave the
    schema's guidance stale."""
    default = ToolRegistry(zone=HONG_KONG).budgets()
    overridden = ToolRegistry(zone=HONG_KONG, budget_overrides={"message_send": 9}).budgets()

    assert default["message_send"] != 9                 # the table's own value
    assert overridden["message_send"] == 9
    # Every OTHER tool is untouched — an override is a delta, not a replacement.
    assert {k: v for k, v in overridden.items() if k != "message_send"} == \
           {k: v for k, v in default.items() if k != "message_send"}

def test_no_override_leaves_the_table_exactly_as_it_is():
    for none in ({}, None):
        assert ToolRegistry(zone=HONG_KONG, budget_overrides=none).budgets() == ToolRegistry(
            zone=HONG_KONG).budgets()

def test_cacheable_tools_matches_the_declared_set():
    from nora.agent.registry import ToolRegistry
    assert ToolRegistry(zone=HONG_KONG).cacheable_tools() == frozenset(
        {"place_read", "route_search", "web_search", "web_fetch",
         "music_read", "social_fetch", "social_search"}
        # location_query is deliberately NOT cacheable: the recall
        # log replays a persisted result verbatim with no guard re-check, so a
        # cached `ok` would outlive the roster it was authorized under.
    )

def test_cacheable_tools_is_a_frozenset_not_a_list():
    from nora.agent.registry import ToolRegistry
    assert isinstance(ToolRegistry(zone=HONG_KONG).cacheable_tools(), frozenset)

def test_no_act_verb_is_ever_read_only():
    """The hard line: the Dreamer may look and may not act.

    A background process that can speak to the group unprompted — or set a
    reminder, or write to the events store — with nobody waiting on it is a
    categorically different thing from one that can only read. This is the test
    that makes that a property of the runtime rather than a convention."""
    assert ACT_VERBS & ToolRegistry(zone=HONG_KONG).read_only_tools() == frozenset()

def test_every_registered_tool_declares_whether_it_only_reads():
    """A tool that neither reads nor acts does not exist."""
    from nora.agent.catalog.entries import NATIVE_TOOLS

    unclassified = {
        name for name, spec in NATIVE_TOOLS.items()
        if not spec.per_pass and not spec.read_only and name not in ACT_VERBS
    }
    assert unclassified == set(), (
        "every native tool must be a read or an act: " + ", ".join(sorted(unclassified))
    )
    assert {n for n, s in NATIVE_TOOLS.items() if s.per_pass} == {"skills"}

def test_read_only_tools_is_the_declared_set():
    """The ceiling, pinned. `read_only_tools()` is not a grant — every adaptor
    declares its own narrower subset by name and the runtime refuses anything
    outside this set — so this test asserts what is GRANTABLE, not what any
    Dreamer run actually holds."""
    assert ToolRegistry(zone=HONG_KONG).read_only_tools() == READ_ONLY

def test_read_only_tools_is_a_frozenset_not_a_list():
    assert isinstance(ToolRegistry(zone=HONG_KONG).read_only_tools(), frozenset)

def test_the_read_and_act_halves_partition_the_table():
    """Read plus act plus the one plugin is the whole table, with no overlap.

    Stated as a partition rather than as two separate memberships because the
    failure this guards is a tool added to one list and forgotten in the other
    — the exact failure `NativeTool`'s own docstring says the table exists to
    prevent."""
    from nora.agent.catalog.entries import NATIVE_TOOLS

    assert READ_ONLY | ACT_VERBS | {"skills"} == set(NATIVE_TOOLS)
    assert not READ_ONLY & ACT_VERBS

def test_a_dreamer_build_omits_noticed_and_people_tools_that_a_tag_turn_holds():
    """Class access: a Dreamer build holds only look and workspace classes, never noticed or
    people tools."""
    tag = {t.tool_name for t in _built_tools(ToolRegistry(zone=HONG_KONG), dream_adaptor="")}
    dreamer = {t.tool_name for t in _built_tools(ToolRegistry(zone=HONG_KONG))}

    assert dreamer - tag == set()
    assert tag - dreamer == {
        "member_update", "message_send", "poll_create", "image_create",
        "music_play", "music_cancel", "music_update",
    }
