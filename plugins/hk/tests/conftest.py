"""The plugin's tests run under core's fixtures and guards, and its catalogue entries join the
tool catalogue for each test and leave it after, so core's tests never see a plugin they did
not enable."""

from __future__ import annotations

from pathlib import Path

import pytest
from _pytest.fixtures import FixtureFunctionDefinition
from nora_hk.plugin import PLUGIN

import tests.conftest as _core
from nora.agent import plugins
from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.groups import NATIVE_TOOL_BUDGETS

# Core's disposable Postgres, the example config, the evaluation template and the rest.
globals().update({name: fixture for name, fixture in vars(_core).items()
                  if isinstance(fixture, FixtureFunctionDefinition)})


@pytest.fixture(autouse=True)
def hk_catalogue():
    tools, budgets = dict(NATIVE_TOOLS), dict(NATIVE_TOOL_BUDGETS)
    plugins.extend_catalogue(PLUGIN)
    yield
    for live, saved in ((NATIVE_TOOLS, tools), (NATIVE_TOOL_BUDGETS, budgets)):
        live.clear()  # type: ignore[attr-defined]
        live.update(saved)  # type: ignore[attr-defined]


def enable_hk(config_path: Path) -> Path:
    """Uncomment the example's Hong Kong block in a copied config, as an operator would."""
    lines = config_path.read_text().splitlines(keepends=True)
    start = next(i for i, line in enumerate(lines) if line.startswith("# >>> hk plugin"))
    end = next(i for i, line in enumerate(lines) if line.startswith("# <<< hk plugin"))
    block = [line[2:] if line.startswith("# ") else line.lstrip("#")
             for line in lines[start + 1:end]]
    config_path.write_text("".join(lines[:start] + block + lines[end + 1:]))
    return config_path


@pytest.fixture
def hk_config_path(tmp_path: Path) -> Path:
    """The example config with the Hong Kong plugin enabled as its block shows."""
    from tests.builders import copy_example_config

    return enable_hk(copy_example_config(tmp_path))


@pytest.fixture
def hk_config(hk_config_path: Path, monkeypatch):
    from nora.config import load

    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    return load(hk_config_path)
