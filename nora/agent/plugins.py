"""Plugins: operator-installed packages that add tools, port adapters, configuration, authored
skills and evaluation cases to a region-neutral core (docs/design/agent/plugins.md). Each publishes
one `Plugin` under the `nora.plugins` entry-point group, named as `[plugins] enabled` names it, and
one not enabled is never imported. All fail closed: an enabled plugin not installed, an invalid
section, or a name shared with core or another plugin is a `PluginError` that stops the process."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from nora.agent.catalog.entries import CORE_TOOL_NAMES, NATIVE_TOOLS
from nora.agent.catalog.groups import NATIVE_TOOL_BUDGETS
from nora.agent.catalog.model import NativeTool

GROUP = "nora.plugins"


class PluginError(ValueError):
    """An enabled plugin that cannot run as configured; the process must not start. A ValueError so
    configuration validation reports it like any other invalid setting."""


class NoSettings(BaseModel):
    """The settings model of a plugin that takes none: any key is refused."""

    model_config = {"extra": "forbid", "frozen": True}


@dataclass(frozen=True)
class PluginContext:
    """What a plugin's builders read: its own validated settings, the core configuration (read
    only) and the resolved credentials."""

    settings: Any
    config: Any
    credentials: Mapping[str, str]


@dataclass(frozen=True)
class Plugin:
    """What one plugin contributes. Every part is optional except its name and settings model."""

    name: str
    # Validates `[plugins.<name>]`; a section that does not validate stops the process.
    settings: type[BaseModel] = NoSettings
    # Catalogue entries, in surface order, joined to the one registry.
    tools: Mapping[str, NativeTool] = field(default_factory=dict)
    # `(tool deps, sources) -> specs`, one per entry in `tools`.
    tool_specs: Callable[[Any, Any], Iterable[Any]] | None = None
    # Builds the clients behind the plugin's tools once per process; None means it needs none.
    sources: Callable[[PluginContext], Any] | None = None
    # Adapters for the core reverse-geocoder port, by the `[presence] geocode_provider` value that
    # selects them: `(context, cache_store, area_screen) -> geocoder | None`.
    geocoders: Mapping[str, Callable[[PluginContext, Any, Any], Any]] = field(
        default_factory=dict)
    # The region's railway as `nora.location.RailLine`s: fixed data, read without the network.
    rail_lines: Callable[[], Sequence[Any]] | None = None
    # Finds the one public place of a name in a town, for a plan's place on the map:
    # `(context) -> (name, search) -> latitude and longitude or None`, whose answers may be kept
    # and shown on any map.
    place_search: Callable[[PluginContext], Any] | None = None
    # Credential variables the plugin reads, so log scrubbing can cover them.
    credential_envs: Callable[[Any], Sequence[str]] = lambda settings: ()
    # Parent directories of authored skill folders, joined to the skill catalogue.
    skill_dirs: tuple[Path, ...] = ()
    # A directory of corpus files whose cases join the like-named core corpora where enabled.
    eval_dir: Path | None = None
    # Sources answering canned `ok` without the network, for the offline evaluation registry.
    canned_sources: Callable[[], Any] | None = None
    # `dotted.path.in.config -> dotted.path.in.[plugins.<name>]`: settings an operator wrote
    # before the plugin existed, accepted where they are while the plugin is enabled.
    config_aliases: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ActivePlugin:
    """An enabled plugin with its validated settings."""

    plugin: Plugin
    settings: Any

    @property
    def name(self) -> str:
        return self.plugin.name

    def context(self, config: Any, credentials: Mapping[str, str]) -> PluginContext:
        return PluginContext(settings=self.settings, config=config, credentials=credentials)


def load(name: str) -> Plugin:
    """The installed plugin `name`, imported only now that it is enabled."""
    found = [ep for ep in entry_points(group=GROUP) if ep.name == name]
    if not found:
        raise PluginError(
            f"plugin {name!r} is enabled in [plugins] but not installed: no {GROUP!r} entry "
            "point has that name. Install it or remove it from [plugins] enabled"
        )
    if len(found) > 1:
        raise PluginError(f"plugin {name!r} is installed by more than one distribution")
    plugin = found[0].load()
    if not isinstance(plugin, Plugin) or plugin.name != name:
        raise PluginError(
            f"the {GROUP!r} entry point {name!r} does not publish a Plugin named {name!r}")
    return plugin


def lift_aliases(data: dict[str, Any], enabled: Sequence[str]) -> None:
    """Move each enabled plugin's aliased settings from where an operator wrote them into its
    `[plugins.<name>]` section, in place. Writing a setting in both places is refused."""
    plugins = data.setdefault("plugins", {})
    for name in enabled:
        section = plugins.setdefault(name, {})
        for source, target in load(name).config_aliases.items():
            *parents, key = source.split(".")
            holder: Any = data
            for part in parents:
                holder = holder.get(part) if isinstance(holder, dict) else None
            if not isinstance(holder, dict) or key not in holder:
                continue
            value = holder.pop(key)
            *target_parents, target_key = target.split(".")
            dest = section
            for part in target_parents:
                dest = dest.setdefault(part, {})
            if target_key in dest:
                raise PluginError(
                    f"[{'.'.join(parents) or source}] {key} and [plugins.{name}."
                    f"{'.'.join(target_parents)}] {target_key} set the same thing; keep one")
            dest[target_key] = value


def resolve(enabled: Sequence[str], sections: Mapping[str, Any]) -> tuple[ActivePlugin, ...]:
    """Validate every enabled plugin's section and refuse any shared tool name."""
    if len(set(enabled)) != len(enabled):
        raise PluginError(f"[plugins] enabled names a plugin twice: {list(enabled)}")
    stray = sorted(set(sections) - set(enabled))
    if stray:
        raise PluginError(
            f"[plugins.{stray[0]}] is configured but {stray[0]!r} is not in [plugins] enabled")
    active: list[ActivePlugin] = []
    owners: dict[str, str] = {}
    for name in enabled:
        plugin = load(name)
        try:
            settings = plugin.settings.model_validate(sections.get(name) or {})
        except ValidationError as exc:
            raise PluginError(f"[plugins.{name}] does not validate: {exc}") from exc
        for tool in plugin.tools:
            if tool in CORE_TOOL_NAMES:
                raise PluginError(f"plugin {name!r} declares tool {tool!r}, which core owns")
            if tool in owners:
                raise PluginError(
                    f"plugins {owners[tool]!r} and {name!r} both declare tool {tool!r}")
            owners[tool] = name
        active.append(ActivePlugin(plugin=plugin, settings=settings))
    return tuple(active)



def extend_catalogue(plugin: Plugin) -> None:
    """Join a plugin's entries to the one tool catalogue for this process; idempotent for the same
    plugin, refused for a name core or another plugin already holds."""
    budgets: dict[str, int] = NATIVE_TOOL_BUDGETS  # type: ignore[assignment]
    for name, entry in plugin.tools.items():
        held = NATIVE_TOOLS.get(name)
        if held is not None and held is not entry:
            owner = "core" if name in CORE_TOOL_NAMES else "another plugin"
            raise PluginError(f"plugin {plugin.name!r} declares tool {name!r}, which "
                              f"{owner} already owns")
        NATIVE_TOOLS[name] = entry
        budgets[name] = entry.budget


def skill_names(directory: Path) -> set[str]:
    """The skills directly under `directory`: each folder holding a SKILL.md, named by its folder
    (a skill whose name differs from its folder is not loaded)."""
    if not directory.is_dir():
        return set()
    return {child.name for child in directory.iterdir()
            if (child / "SKILL.md").is_file() or (child / "skill.md").is_file()}


def skill_dirs(active: Sequence[ActivePlugin], core_dir: Path) -> list[Path]:
    """The enabled plugins' authored skill directories, in order, for the skill catalogue;
    a skill name that core or another plugin already uses is refused."""
    seen = dict.fromkeys(skill_names(core_dir), "core")
    dirs: list[Path] = []
    for item in active:
        for directory in item.plugin.skill_dirs:
            for name in sorted(skill_names(directory)):
                if name in seen:
                    raise PluginError(f"plugin {item.name!r} authors skill {name!r}, which "
                                      f"{seen[name]!r} already has")
                seen[name] = item.name
            dirs.append(directory)
    return dirs
