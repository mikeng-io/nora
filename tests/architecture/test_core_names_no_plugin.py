"""Core names no plugin (docs/design/agent/plugins.md «Rules»): nothing under `nora/`, code,
doctrine or core skills, imports a plugin's package or names one of its tools. A plugin may name
core; core is region-neutral and never learns which plugins exist.

Read off the source: each in-repo plugin's package from its `nora.plugins` entry point, its tool
names from the string keys of its `TOOLS` catalogue."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CORE = ROOT / "nora"


def _plugin_packages() -> dict[str, Path]:
    """`package name -> its directory` for every plugin in `plugins/`."""
    found = {}
    for project in sorted((ROOT / "plugins").glob("*/pyproject.toml")):
        points = tomllib.loads(project.read_text())["project"]["entry-points"]["nora.plugins"]
        for target in points.values():
            package = target.split(":")[0].split(".")[0]
            found[package] = project.parent / package
    return found


def _tool_names(package: Path) -> set[str]:
    names = set()
    for path in package.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict)
                    and any(getattr(t, "id", None) == "TOOLS" for t in node.targets)):
                names |= {k.value for k in node.value.keys
                          if isinstance(k, ast.Constant) and isinstance(k.value, str)}
    return names


PACKAGES = _plugin_packages()
TOOLS = set().union(*(_tool_names(path) for path in PACKAGES.values()))


def test_the_plugins_are_found():
    """The positive control: a reader that found nothing would pass everything below."""
    assert "nora_hk" in PACKAGES
    assert {"weather_read", "parking_read", "parking_search"} <= TOOLS


def test_core_imports_no_plugin_package():
    offenders = []
    for path in sorted(CORE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            modules = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                       else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            offenders += [f"{path.relative_to(ROOT)}:{node.lineno} {module}"
                          for module in modules if module.split(".")[0] in PACKAGES]
    assert offenders == []


def test_core_code_doctrine_and_skills_name_no_plugin_tool():
    pattern = re.compile(r"\b(" + "|".join(sorted(map(re.escape, TOOLS))) + r")\b")
    offenders = []
    for path in sorted(p for p in CORE.rglob("*") if p.suffix in {".py", ".md", ".yaml"}):
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if match := pattern.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{number} {match.group(1)}")
    assert offenders == []
