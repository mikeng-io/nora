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


def plugin_rail_lines(cfg: Config) -> tuple[Any, ...]:
    """The railway lines the enabled plugins know, for the ride guessed on a past trip."""
    return tuple(line for active in cfg.active_plugins if active.plugin.rail_lines is not None
                 for line in active.plugin.rail_lines())


def plugin_place_search(cfg: Config) -> Any:
    """What the first enabled plugin that knows its region's places finds one by, or None."""
    return next((active.plugin.place_search(active.context(cfg, cfg.credentials))
                 for active in cfg.active_plugins if active.plugin.place_search is not None), None)


def plugin_geocoder(
    cfg: Config, environ: Mapping[str, str], cache_store: Any, area_screen: Callable[..., Any],
) -> Any:
    """The geocoder an enabled plugin supplies for `[presence] geocode_provider`, or None."""
    for active in cfg.active_plugins:
        build = active.plugin.geocoders.get(cfg.presence.geocode_provider)
        if build is not None:
            return build(active.context(cfg, environ), cache_store, area_screen)
    return None


# The plugins an evaluation runs: the config's `enabled`, or with no config to name them (`None`),
# every installed plugin. An enabled plugin that is not installed is refused.
def _evaluated(enabled: Sequence[str] | None) -> tuple[Plugin, ...]:
    if enabled is not None:
        return tuple(load(name) for name in enabled)
    found = (ep.load() for ep in sorted(entry_points(group=GROUP), key=lambda ep: ep.name))
    return tuple(plugin for plugin in found if isinstance(plugin, Plugin))


def plugin_eval_dirs(enabled: Sequence[str] | None) -> tuple[Path, ...]:
    """The case directories of the plugins an evaluation runs (`_evaluated`)."""
    return tuple(p.eval_dir for p in _evaluated(enabled) if p.eval_dir is not None)


def canned_plugin_tools(enabled: Sequence[str] | None) -> tuple[tuple[Plugin, Any], ...]:
    """`(plugin, canned sources)` of the plugins an evaluation runs, for the offline registry."""
    return tuple((p, p.canned_sources()) for p in _evaluated(enabled)
                 if p.tools and p.canned_sources is not None)
