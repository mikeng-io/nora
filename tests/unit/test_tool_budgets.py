"""Native tool budgets and the discovered tool surface."""

from __future__ import annotations

from typing import Any

from nora.agent.guards import ReplyGuard
from nora.agent.mcp import McpToolGroup, aggregate_budgeted_tools
from nora.agent.registry import ToolRegistry
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.unit.test_tool_registry import (
    _built_tools,
    _deliverer,
    _FakePersons,
    _FakeStore,
    _room,
)

# ---- discovered MCP tools ----------------------------------------------------

class _FakeMcpTool:
    def __init__(self, tool_name: str) -> None:
        self.tool_name = tool_name


def _mcp_groups() -> dict[str, McpToolGroup]:
    return {
        "demo": McpToolGroup(
            budget=5,
            tools=(_FakeMcpTool("demo_server_status"), _FakeMcpTool("demo_weekly")),
        ),
    }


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


class _SpyMcpTool:
    """A discovered tool that records each call it actually runs."""

    def __init__(self, tool_name: str, ran: list[str]) -> None:
        self.tool_name = tool_name
        self.tool_type = "mcp"
        self._ran = ran

    async def stream(self, tool_use: dict, invocation_state: dict, **kwargs: Any):
        self._ran.append(tool_use["toolUseId"])
        yield {"ok": self.tool_name}


class _BudgetTestEnvelope:
    def stream(self, _act, call, _judge, _duplicate):
        return call()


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


# ---- [llm.budgets]: a per-deployment DELTA, not a second table -------------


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


def test_cacheable_tools_is_a_frozenset_not_a_list():
    from nora.agent.registry import ToolRegistry
    assert isinstance(ToolRegistry(zone=HONG_KONG).cacheable_tools(), frozenset)


# ---- read/act: the Dreamer's ceiling ----------------------------------------
