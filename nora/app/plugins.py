"""Composes the enabled plugins (docs/design/agent/plugins.md): their tools' sources, their
adapters for core ports, their authored skills and, for the evaluation suite, their cases."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from nora.agent.plugins import GROUP, Plugin, skill_dirs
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


def plugin_credential_envs(cfg: Config) -> tuple[str, ...]:
    """Every credential variable an enabled plugin reads, for log scrubbing."""
    return tuple(env for active in cfg.active_plugins
                 for env in active.plugin.credential_envs(active.settings))


def installed_eval_dirs() -> tuple[Path, ...]:
    """The case directories of every installed plugin: its cases run only where it is installed."""
    dirs = []
    for ep in sorted(entry_points(group=GROUP), key=lambda ep: ep.name):
        plugin = ep.load()
        if isinstance(plugin, Plugin) and plugin.eval_dir is not None:
            dirs.append(plugin.eval_dir)
    return tuple(dirs)
