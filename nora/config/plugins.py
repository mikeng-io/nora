"""`[plugins]`: which installed plugins run, and each one's `[plugins.<name>]` section, which the
plugin's own settings model validates (docs/design/agent/plugins.md). Loading and checking the
plugins is `nora.agent.plugins`; this module holds only what `Config` reads and calls."""

from __future__ import annotations

import copy
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PluginsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: tuple[str, ...] = ()
    sections: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _sections_beside_enabled(cls, data: object) -> object:
        if isinstance(data, dict) and "sections" not in data:
            rest = dict(data)
            return {"enabled": rest.pop("enabled", ()), "sections": rest}
        return data


def lift_plugin_aliases(data: object) -> object:
    """The raw config with each enabled plugin's aliased settings moved into its section, from
    where the operator wrote them before the plugin existed (`Plugin.config_aliases`)."""
    plugins = data.get("plugins") if isinstance(data, dict) else None
    enabled = plugins.get("enabled") if isinstance(plugins, dict) else None
    if not isinstance(data, dict) or not isinstance(enabled, list | tuple) or not enabled:
        return data
    from nora.agent.plugins import lift_aliases

    data = copy.deepcopy(data)
    lift_aliases(data, [str(name) for name in enabled])
    return data


def active_plugins(plugins: PluginsConfig) -> tuple[Any, ...]:
    """The enabled plugins, each with its validated settings."""
    from nora.agent.plugins import resolve

    return resolve(plugins.enabled, plugins.sections)


def check_geocoder(plugins: PluginsConfig, provider: str) -> None:
    """Refuse a `[presence] geocode_provider` that is neither Google nor an enabled plugin's."""
    known = {"google"}.union(*(a.plugin.geocoders for a in active_plugins(plugins)))
    if provider not in known:
        raise ValueError(f"[presence] geocode_provider {provider!r} is not available. "
                         f"Known providers: {', '.join(sorted(known))}")


def check_budget_names(plugins: PluginsConfig, budgets: Iterable[str]) -> None:
    """Refuse a `[llm.budgets]` name that is neither core's tool nor an enabled plugin's."""
    from nora.agent.catalog.entries import CORE_TOOL_NAMES

    known = set(CORE_TOOL_NAMES).union(*(a.plugin.tools for a in active_plugins(plugins)))
    for name in budgets:
        if name not in known:
            raise ValueError(f"[llm.budgets] names an unknown tool {name!r}. "
                             f"Known tools: {', '.join(sorted(known))}")
