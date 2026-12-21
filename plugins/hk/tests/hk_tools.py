"""Build the plugin's tools the way the registry does: through `build_tool_specs`."""

from __future__ import annotations

from typing import Any

from nora_hk.plugin import PLUGIN
from nora_hk.sources import HkSources


def hk_specs(sources: HkSources | None = None, **deps: Any) -> dict[str, Any]:
    """`name -> spec` for the whole surface with this plugin enabled over `sources`."""
    from nora.agent.tools import build_tool_specs
    from nora.obs.metrics import Metrics

    kwargs: dict[str, Any] = {
        "store": None, "conversation_id": "c", "conversation_type": "group",
        "persons": None, "deliverer": None, "room": None, "transit_source": None,
        "metrics": Metrics(),
    }
    kwargs.update(deps)
    specs = build_tool_specs(plugins=[(PLUGIN, sources or HkSources())], **kwargs)
    return {spec.name: spec for spec in specs}
