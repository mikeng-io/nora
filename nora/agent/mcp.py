"""Discover reachable MCP servers at startup and bind their Strands tools. Accept plain settings
from the composition root because the agent layer cannot import configuration."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any

from strands.tools.mcp.mcp_client import MCPClient
from strands.types._events import ToolResultEvent
from strands.types.tools import AgentTool

from nora.agent.catalog.groups import NATIVE_TOOL_BUDGETS
from nora.memory import ActAuthority, ActEnvelope, Outcome, declare_act, note_looked_up

log = logging.getLogger("nora.agent.mcp")


@dataclass(frozen=True)
class McpMount:
    """One MCP server to connect to, as a plain domain value."""

    name: str
    base_url: str
    token_env: str
    budget: int


@dataclass(frozen=True)
class McpToolGroup:
    """Keep each server's discovered tools with the budget shared by its tools."""

    budget: int
    tools: tuple[Any, ...]
    name: str = ""


def _mounted_outcome(event: Any) -> Outcome | None:
    if not isinstance(event, ToolResultEvent):
        return None
    return Outcome(
        "done" if event.exception is None and event.tool_result.get("status") == "success"
        else "uncertain"
    )


async def stream_mounted(
    tool: Any, tool_use: Any, invocation_state: Any, *, mount: str,
    envelope: ActEnvelope | None, **kwargs: Any,
) -> AsyncIterator[Any]:
    request_id = str(tool_use["toolUseId"])
    if envelope is None:
        yield ToolResultEvent({
            "toolUseId": request_id, "status": "error",
            "content": [{"text": "The tool's act recorder is unavailable."}],
        })
        return
    act = declare_act(
        "mcp.invoke", f"mcp:{mount}:{tool.tool_name}", event=request_id,
        request_id=request_id, authority=ActAuthority(None),
    )
    duplicate = ToolResultEvent({
        "toolUseId": request_id, "status": "error",
        "content": [{"text": "This invocation was already recorded."}],
    })
    async for event in envelope.stream(
        act, lambda: tool.stream(tool_use, invocation_state, **kwargs), _mounted_outcome, duplicate,
    ):
        yield event


class _AggregateBudget:
    """One MCP server's ceiling for one surface: every tool of the server draws on it."""

    def __init__(self, budget: int) -> None:
        self._budget = budget
        self._admitted = 0

    def admit(self) -> bool:
        if self._admitted >= self._budget:
            return False
        self._admitted += 1
        return True


class _AggregateBudgetedTool(AgentTool):
    """A mounted tool whose invocation also draws on its server's shared budget."""

    def __init__(
        self, tool: Any, aggregate: _AggregateBudget, *, mount: str, envelope: Any,
    ) -> None:
        super().__init__()
        self._tool = tool
        self._aggregate = aggregate
        self._mount, self._envelope = mount, envelope

    @property
    def tool_name(self) -> str:
        return str(self._tool.tool_name)

    @property
    def tool_spec(self) -> Any:
        return self._tool.tool_spec

    @property
    def tool_type(self) -> str:
        return str(self._tool.tool_type)

    async def stream(self, tool_use: Any, invocation_state: Any, **kwargs: Any) -> Any:
        if not self._aggregate.admit():
            yield ToolResultEvent({
                "toolUseId": tool_use["toolUseId"], "status": "error",
                "content": [{"text": "This server's budget for this turn is spent; "
                                     "answer from what you already have."}],
            })
            return
        note_looked_up(None)  # Somebody else's tool: `turn_recording.NOT_KNOWN`.
        async for event in stream_mounted(
            self._tool, tool_use, invocation_state, mount=self._mount,
            envelope=self._envelope, **kwargs,
        ):
            yield event


def aggregate_budgeted_tools(group: McpToolGroup, envelope: Any = None) -> list[Any]:
    """`group`'s tools, each gated on the one aggregate budget its server shares."""
    aggregate = _AggregateBudget(group.budget)
    return [
        _AggregateBudgetedTool(tool, aggregate, mount=group.name, envelope=envelope)
        for tool in group.tools
    ]


def build_mcp_tools(
    mounts: dict[str, McpMount], *, credentials: Mapping[str, str] | None = None,
) -> dict[str, McpToolGroup]:
    """Isolate mount failures so one unreachable server cannot prevent startup. An absent server is
    unconfigured, unreachable or token-rejected, indistinguishably; the bearer token is read only
    inside Strands' `${env:VAR}` interpolation."""
    groups: dict[str, McpToolGroup] = {}
    # Reserve native names first because remote servers choose names and must never displace
    # built-ins.
    claimed: set[str] = set(NATIVE_TOOL_BUDGETS)
    for mount in mounts.values():
        server_config = {
            mount.name: {
                "url": mount.base_url,
                "headers": {"Authorization": (f"Bearer {credentials.get(mount.token_env, '')}"
                                               if credentials is not None else
                                               f"Bearer ${{env:{mount.token_env}}}")},
            }
        }
        try:
            # mcp 1.29.0 / Strands 1.50.2 silently drop failed batch mounts, breaking pairing.
            (client,) = MCPClient.load_servers(server_config)
        except Exception:
            log.warning(
                "mcp server %r config could not be resolved, its tools are absent",
                mount.name,
                exc_info=True,
            )
            continue
        try:
            client.start()
        except Exception:
            log.warning(
                "mcp server %r failed to connect, its tools are absent", mount.name, exc_info=True
            )
            continue
        try:
            discovered = client.list_tools_sync()
        except Exception:
            log.warning(
                "mcp server %r connected but tool discovery failed, its tools are absent",
                mount.name,
                exc_info=True,
            )
            continue
        # First configured server wins collisions in deterministic dictionary order.
        kept = []
        for tool in discovered:
            if tool.tool_name in claimed:
                log.warning(
                    "mcp server %r tool %r collides with an already-registered "
                    "tool name, dropping it (that server's other tools are "
                    "unaffected)",
                    mount.name, tool.tool_name,
                )
                continue
            claimed.add(tool.tool_name)
            kept.append(tool)
        groups[mount.name] = McpToolGroup(budget=mount.budget, tools=tuple(kept), name=mount.name)
    return groups
