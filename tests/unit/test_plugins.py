"""Plugins (docs/design/agent/plugins.md): an enabled plugin joins the one registry with its
tools, settings and skills; anything that cannot run as configured stops the process; a plugin
not enabled contributes nothing."""

from __future__ import annotations

from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict

from nora.agent import plugins
from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.groups import NATIVE_TOOL_BUDGETS
from nora.agent.catalog.model import NativeTool
from nora.agent.plugins import Plugin, PluginError
from nora.agent.registry import ToolRegistry
from nora.agent.toolkit.spec import _spec
from nora.config import ConfigError, load


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str = "https://generated.example/feed"
    timeout_seconds: float = 5.0


async def sample_read_call() -> dict:
    """Read the generated feed. Call this when somebody asks about it.

    Returns `status`: ok or unavailable.
    """
    return {"status": "ok"}


SAMPLE = Plugin(
    name="sample",
    settings=_Settings,
    tools={"sample_read": NativeTool(3, tool_class="look", read_only=True,
                                     output_contract="three_state")},
    tool_specs=lambda deps, sources: (_spec("sample_read", sample_read_call),),
    sources=lambda context: context.settings.url,
    config_aliases={"tool_origins.sample_url": "url"},
)
#: Declares a tool core already owns.
SHADOW = Plugin(name="shadow", tools={"web_search": NativeTool(1, tool_class="look")})
#: Declares the same tool as SAMPLE.
TWIN = Plugin(name="twin", tools={"sample_read": NativeTool(1, tool_class="look")})
NOT_A_PLUGIN = object()


@pytest.fixture(autouse=True)
def installed(monkeypatch):
    """Installed in this process: the module's plugins, behind the real entry-point lookup."""
    points = [EntryPoint(name, f"{__name__}:{attr}", plugins.GROUP) for name, attr in (
        ("sample", "SAMPLE"), ("shadow", "SHADOW"), ("twin", "TWIN"), ("odd", "NOT_A_PLUGIN"))]
    monkeypatch.setattr(plugins, "entry_points", lambda *, group: [
        point for point in points if point.group == group])


@pytest.fixture(autouse=True)
def catalogue():
    tools, budgets = dict(NATIVE_TOOLS), dict(NATIVE_TOOL_BUDGETS)
    yield
    for live, saved in ((NATIVE_TOOLS, tools), (NATIVE_TOOL_BUDGETS, budgets)):
        live.clear()  # type: ignore[attr-defined]
        live.update(saved)  # type: ignore[attr-defined]


def _with_plugins(path: Path, text: str) -> Path:
    path.write_text(path.read_text() + "\n" + text)
    return path


def _load(example_config_path: Path, text: str, monkeypatch):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    return load(_with_plugins(example_config_path, text))


def test_an_enabled_plugin_is_loaded_with_its_validated_settings(example_config_path, monkeypatch):
    cfg = _load(example_config_path, '[plugins]\nenabled = ["sample"]\n'
                '[plugins.sample]\ntimeout_seconds = 9.0\n', monkeypatch)
    (active,) = cfg.active_plugins
    assert active.plugin is SAMPLE
    assert active.settings == _Settings(timeout_seconds=9.0)


def test_an_enabled_plugin_that_is_not_installed_stops_the_process(
    example_config_path, monkeypatch,
):
    with pytest.raises(ConfigError, match="'absent' is enabled in \\[plugins\\] but not installed"):
        _load(example_config_path, '[plugins]\nenabled = ["absent"]\n', monkeypatch)


def test_an_entry_point_that_is_not_a_plugin_stops_the_process(example_config_path, monkeypatch):
    with pytest.raises(ConfigError, match="does not publish a Plugin named 'odd'"):
        _load(example_config_path, '[plugins]\nenabled = ["odd"]\n', monkeypatch)


def test_a_plugin_section_that_does_not_validate_stops_the_process(
    example_config_path, monkeypatch,
):
    with pytest.raises(ConfigError, match=r"\[plugins.sample\] does not validate"):
        _load(example_config_path, '[plugins]\nenabled = ["sample"]\n'
              '[plugins.sample]\nretries = 3\n', monkeypatch)


def test_a_section_for_a_plugin_that_is_not_enabled_stops_the_process(
    example_config_path, monkeypatch,
):
    with pytest.raises(ConfigError, match="'sample' is not in \\[plugins\\] enabled"):
        _load(example_config_path, '[plugins.sample]\nurl = "https://x.example"\n', monkeypatch)


@pytest.mark.parametrize("enabled,match", [
    ('["shadow"]', "declares tool 'web_search', which core owns"),
    ('["sample", "twin"]', "'sample' and 'twin' both declare tool 'sample_read'"),
])
def test_a_tool_name_shared_with_core_or_another_plugin_stops_the_process(
    example_config_path, monkeypatch, enabled, match,
):
    with pytest.raises(ConfigError, match=match):
        _load(example_config_path, f"[plugins]\nenabled = {enabled}\n", monkeypatch)


def test_a_setting_written_before_the_plugin_existed_is_read_where_it_was(
    example_config_path, monkeypatch,
):
    example_config_path.write_text(example_config_path.read_text()
                                   + '\n[tool_origins]\nsample_url = "https://old.example/feed"\n')
    cfg = _load(example_config_path, '[plugins]\nenabled = ["sample"]\n', monkeypatch)
    assert cfg.active_plugins[0].settings.url == "https://old.example/feed"
    with pytest.raises(ConfigError, match="set the same thing; keep one"):
        _load(example_config_path, '[plugins.sample]\nurl = "https://new.example/feed"\n',
              monkeypatch)


def test_an_aliased_setting_without_its_plugin_enabled_is_an_unknown_key(
    example_config_path, monkeypatch,
):
    example_config_path.write_text(
        example_config_path.read_text() + '\n[tool_origins]\nsample_url = "https://x.example"\n')
    with pytest.raises(ConfigError, match="sample_url"):
        _load(example_config_path, "", monkeypatch)


def test_a_budget_may_name_an_enabled_plugins_tool(example_config_path, monkeypatch):
    text = example_config_path.read_text().replace(
        "[llm.budgets]\n", "[llm.budgets]\nsample_read = 2\n", 1)
    example_config_path.write_text(text)
    with pytest.raises(ConfigError, match="unknown tool 'sample_read'"):
        _load(example_config_path, "", monkeypatch)
    assert _load(example_config_path, '[plugins]\nenabled = ["sample"]\n',
                 monkeypatch).llm.budgets["sample_read"] == 2


def _surface(registry: ToolRegistry) -> set[str]:
    return {spec.name for spec in registry._introspection_specs()}


def test_an_enabled_plugins_tools_join_the_registry_and_its_budgets():
    registry = ToolRegistry(plugins=[(SAMPLE, "https://generated.example/feed")])
    assert "sample_read" in _surface(registry)
    assert registry.budgets()["sample_read"] == 3
    assert "sample_read" in registry.read_only_tools()
    assert "sample_read" in registry.tool_catalogue()


def test_a_plugin_that_is_not_enabled_contributes_nothing():
    """Absent, not `unavailable`: no spec, no budget, no catalogue line."""
    registry = ToolRegistry()
    assert "sample_read" not in _surface(registry)
    assert "sample_read" not in registry.budgets()
    assert "sample_read" not in registry.tool_catalogue()


def test_a_tool_a_plugin_declares_but_does_not_build_is_a_drifted_surface():
    hollow = Plugin(name="sample", tools=SAMPLE.tools, tool_specs=lambda deps, sources: ())
    with pytest.raises(RuntimeError, match="tool surface drifted"):
        ToolRegistry(plugins=[(hollow, None)])._introspection_specs()


@pytest.mark.parametrize("core_name", ["web_search", "message_send"])
def test_a_plugin_that_builds_a_core_tool_beside_its_own_stops_startup(core_name):
    """Only `Plugin.tools` is checked against core when the config loads; a spec built beyond
    them would replace core's tool, so the registry refuses it when it is built."""
    rogue = Plugin(name="sample", tools=SAMPLE.tools, tool_specs=lambda deps, sources: (
        _spec("sample_read", sample_read_call), _spec(core_name, sample_read_call)))
    with pytest.raises(PluginError, match=f"built tool '{core_name}'"):
        ToolRegistry(plugins=[(rogue, None)])


_OTHER = {"other_read": NativeTool(1, tool_class="look")}


@pytest.mark.parametrize("second", [
    # Declares only its own tool but also builds the first plugin's.
    Plugin(name="other", tools=_OTHER, tool_specs=lambda deps, sources: (
        _spec("other_read", sample_read_call), _spec("sample_read", sample_read_call))),
    # Shares the first plugin's very entry, so the catalogue admits it; the surface does not.
    Plugin(name="twin", tools=SAMPLE.tools, tool_specs=SAMPLE.tool_specs),
], ids=["undeclared", "shared_entry"])
def test_a_tool_two_plugins_build_stops_startup(second):
    with pytest.raises(PluginError, match="built tool 'sample_read'"):
        ToolRegistry(plugins=[(SAMPLE, None), (second, None)])


def _skill(directory: Path, name: str) -> None:
    (directory / name).mkdir(parents=True)
    (directory / name / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Load when generated.\n---\n\nGenerated.\n")


def test_a_plugins_authored_skill_directories_are_handed_over_in_order(tmp_path):
    _skill(tmp_path / "core", "navigation")
    _skill(tmp_path / "sample", "feeds")
    authored = Plugin(name="sample", skill_dirs=(tmp_path / "sample",))
    active = plugins.ActivePlugin(plugin=authored, settings=None)
    assert plugins.skill_dirs([active], tmp_path / "core") == [tmp_path / "sample"]


def test_a_skill_name_shared_with_core_or_another_plugin_stops_the_process(tmp_path):
    _skill(tmp_path / "core", "navigation")
    _skill(tmp_path / "sample", "navigation")
    _skill(tmp_path / "twin", "feeds")
    _skill(tmp_path / "other", "feeds")
    shadow = plugins.ActivePlugin(
        Plugin(name="sample", skill_dirs=(tmp_path / "sample",)), None)
    with pytest.raises(PluginError, match="authors skill 'navigation', which 'core' already has"):
        plugins.skill_dirs([shadow], tmp_path / "core")
    twins = [plugins.ActivePlugin(Plugin(name=name, skill_dirs=(tmp_path / name,)), None)
             for name in ("twin", "other")]
    with pytest.raises(PluginError, match="'other' authors skill 'feeds', which 'twin'"):
        plugins.skill_dirs(twins, tmp_path / "core")


def test_the_skill_catalogue_reads_a_plugins_skills_and_admits_its_tools(tmp_path):
    """The catalogue lists an enabled plugin's skills after core's, and a skill (authored or
    learned) may name the plugin's tools even before the registry joins them to the catalogue."""
    from types import SimpleNamespace

    from nora.app import composition_skills

    _skill(tmp_path / "skills", "navigation")
    _skill(tmp_path / "sample", "feeds")
    authored = Plugin(name="sample", tools=SAMPLE.tools, skill_dirs=(tmp_path / "sample",))
    cfg = SimpleNamespace(
        doctrine=SimpleNamespace(dir=tmp_path / "doctrine"),
        active_plugins=(plugins.ActivePlugin(authored, None),),
    )
    assert composition_skills.skill_dirs(cfg) == [tmp_path / "skills", tmp_path / "sample"]
    assert "sample_read" not in NATIVE_TOOLS
    assert "sample_read" in composition_skills.known_tools(cfg)


def test_the_portal_lists_a_plugins_skills_beside_cores(tmp_path):
    import asyncio

    from nora.web.skills import build_skills_payload

    _skill(tmp_path / "skills", "navigation")
    _skill(tmp_path / "sample", "feeds")
    dirs = [tmp_path / "skills", tmp_path / "sample"]
    payload = asyncio.run(build_skills_payload(skills_dir=dirs))
    assert sorted(s["name"] for s in payload) == ["feeds", "navigation"]
