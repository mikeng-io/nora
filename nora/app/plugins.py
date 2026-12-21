"""Composes the enabled plugins (docs/design/agent/plugins.md): their tools' sources, their
adapters for core ports, their authored skills and, for the evaluation suite, their cases."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from nora.agent.plugins import GROUP, Plugin, load, skill_dirs
from nora.config import Config


def plugin_tools(cfg: Config) -> tuple[tuple[Plugin, Any], ...]:
    """`(plugin, sources)` for each enabled plugin that declares tools, sources built once."""
    out = []
    for active in cfg.active_plugins:
        if not active.plugin.tools:
            continue
        build = active.plugin.sources
        context = active.context(cfg, cfg.credentials)
        out.append((active.plugin, build(context) if build is not None else None))
    return tuple(out)


def plugin_skill_dirs(cfg: Config, core_dir: Path) -> list[Path]:
    """The enabled plugins' authored skill directories, a plain list the skill catalogue reads
    after core's own `core_dir`; a name shared with core or another plugin is refused."""
    return skill_dirs(cfg.active_plugins, core_dir)


def plugin_geocoder(
    cfg: Config, environ: Mapping[str, str], cache_store: Any, area_screen: Callable[..., Any],
) -> tuple[bool, Any]:
    """`(found, geocoder)` for `[presence] geocode_provider` when an enabled plugin supplies it."""
    for active in cfg.active_plugins:
        build = active.plugin.geocoders.get(cfg.presence.geocode_provider)
        if build is not None:
            return True, build(active.context(cfg, environ), cache_store, area_screen)
    return False, None


def plugin_eval_dirs(enabled: Sequence[str] | None) -> tuple[Path, ...]:
    """The case directories of the `enabled` plugins, or with no config to name them (`None`),
    of every installed plugin. An enabled plugin that is not installed is refused."""
    if enabled is not None:
        found = (load(name) for name in enabled)
    else:
        found = (ep.load() for ep in sorted(entry_points(group=GROUP), key=lambda ep: ep.name))
    return tuple(plugin.eval_dir for plugin in found
                 if isinstance(plugin, Plugin) and plugin.eval_dir is not None)
