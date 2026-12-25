from __future__ import annotations

from collections.abc import Mapping

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.model import TOOL_OCCASIONS, ToolClass

NATIVE_TOOL_BUDGETS: Mapping[str, int] = {name: spec.budget for name, spec in NATIVE_TOOLS.items()}


def tools_in_classes(*classes: ToolClass) -> frozenset[str]:
    """Return every native tool whose declared class is in `classes`."""
    wanted = frozenset(classes)
    return frozenset(name for name, spec in NATIVE_TOOLS.items() if spec.tool_class in wanted)

HOT_TOOLS: frozenset[str] = frozenset(
    {
        "web_search",
        "message_send",
        "web_fetch",
        "clock_read",
        "graph_search",
        "graph_commit",
    }
)


def hot_tools(occasion: str | None = None) -> frozenset[str]:
    """Add occasion-specific tools to the common set. None means text. Reject unknown occasions so a
    typo cannot silently give a voice turn the text set."""
    if occasion is None:
        return HOT_TOOLS
    if occasion not in TOOL_OCCASIONS:
        raise ValueError(f"unknown tool occasion {occasion!r}; known: {sorted(TOOL_OCCASIONS)}")
    return HOT_TOOLS | frozenset(
        name for name, spec in NATIVE_TOOLS.items() if occasion in spec.hot_on
    )


LOADER_TOOL = "tool_load"

TRANSCRIPT_READ_MAX = 60

TRANSCRIPT_READ_DEFAULT = 25

COMPUTER_TOOLS: frozenset[str] = frozenset(
    {
        "computer_run",
        "computer_read",
        "computer_write",
        "computer_edit",
        "computer_export",
        "computer_import",
        "computer_session_list",
        "web_browse",
        "computer_capture",
        "computer_cancel",
    }
)

SUBAGENT_TOOLS: frozenset[str] = frozenset(
    {
        "subagent_create",
        "subagent_list",
        "subagent_read",
        "subagent_cancel",
    }
)

#: What puts something to people to answer in the portal: built only while `[cards]` is on.
CARD_TOOLS: frozenset[str] = frozenset({"draft_create", "offer_create"})
VIDEO_TOOLS: frozenset[str] = frozenset({"video_create"})

DOCUMENT_TOOLS: frozenset[str] = frozenset(
    {"document_publish", "document_read", "document_set_status", "document_list", "document_revise"}
)

SOCIAL_ACTION_TOOLS: frozenset[str] = frozenset(
    {"social_engage", "social_relation", "social_publish"}
)

GRAPH_TOOLS: frozenset[str] = frozenset({"graph_search", "graph_read", "graph_dispute"})

# These tools are offered by a graph pass through its own dependencies.
GRAPH_PASS_TOOLS: frozenset[str] = frozenset({"graph_commit"})


def tool_names() -> tuple[str, ...]:
    """Every native tool's name, without the tools only one pass is given."""
    return tuple(name for name, spec in NATIVE_TOOLS.items() if not spec.per_pass)
