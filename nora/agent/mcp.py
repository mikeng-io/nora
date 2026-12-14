"""Discover reachable MCP servers at startup and bind their Strands tools. Accept plain settings
from the composition root because the agent layer cannot import configuration."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any

from strands.tools.mcp.mcp_client import MCPClient
from strands.types._events import ToolResultEvent

from nora.agent.catalog.groups import NATIVE_TOOL_BUDGETS
from nora.memory import ActAuthority, ActEnvelope, Outcome, declare_act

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
