"""Build the plugin's tools the way the registry does: through `build_tool_specs`."""

from __future__ import annotations

from typing import Any

from nora_hk.plugin import PLUGIN
from nora_hk.sources import HkSources


def hk_specs(
    sources: HkSources | None = None,
    *,
    turn: Any = None,
    collaborators: Any = None,
) -> dict[str, Any]:
    """`name -> spec` for the whole surface with this plugin enabled over `sources`."""
    from nora.agent.tool_deps import ToolCollaborators, ToolDeps, TurnDeps
    from nora.agent.tools import build_tool_specs
    from nora.obs.metrics import Metrics
    from tests.builders import HONG_KONG

    bound_turn = turn if turn is not None else TurnDeps(
        store=None, conversation_id="c", conversation_type="group",
        persons=None, deliverer=None, room=None, metrics=Metrics(),
    )
    specs = build_tool_specs(
        deps=ToolDeps(
            turn=bound_turn,
            zone=HONG_KONG,
            collaborators=collaborators if collaborators is not None else ToolCollaborators(),
        ),
        plugins=[(PLUGIN, sources or HkSources())],
    )
    return {spec.name: spec for spec in specs}
