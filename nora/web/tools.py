"""Read the live registry because only agent code may import Strands. Fetch current descriptions and
declarations without caching so deploys need no frontend rebuild."""

from __future__ import annotations

from typing import Any

from nora.agent.registry import ToolRegistry


def build_tools_payload() -> list[dict[str, Any]]:
    """Sort callable tools by name. The registry logs introspection failures and drops only the
    affected description to keep the endpoint available."""
    return list(ToolRegistry().catalog())
