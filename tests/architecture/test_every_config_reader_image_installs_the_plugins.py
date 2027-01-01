"""An image whose process loads Nora's config installs the plugins that config may enable.

v8.0.0 shipped a discord-bridge and a bridge-projection without them. The first config that
enabled a plugin stopped the one and made the other publish deny for every room.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts import release_bundle
from scripts.release_bundle import BUILDS, PYTHON_ENTRIES

ROOT = Path(__file__).resolve().parents[2]


def _extras(dockerfile: str) -> set[str]:
    return set(re.findall(r"--extra (\S+)", (ROOT / dockerfile).read_text(encoding="utf-8")))


READERS = {
    entry: name
    for name, entries in PYTHON_ENTRIES.items()
    for entry in entries
    if re.search(r"\bconfig\.load\b", (ROOT / entry).read_text(encoding="utf-8"))
}


def test_the_two_readers_are_found():
    assert READERS == {
        "deploy/bridge-projection/entry.py": "bridge",
        "deploy/discord-bridge/entry.py": "bridge",
    }


@pytest.mark.parametrize("name", sorted(set(READERS.values())))
def test_a_config_reader_installs_every_plugin_that_nora_installs(name):
    plugins = {p.parent.name for p in (ROOT / "plugins").glob("*/pyproject.toml")}
    dockerfile = BUILDS[name][1]
    assert plugins & _extras("Dockerfile") == plugins & _extras(dockerfile) != set()
    recipe = (ROOT / dockerfile).read_text(encoding="utf-8")
    assert "\nCOPY --chown=nora:nora plugins/ ./plugins/\n" in recipe


def test_a_changed_plugin_rebuilds_only_the_images_that_install_it(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_WORKFLOW_SHA", raising=False)
    monkeypatch.setattr(release_bundle, "_closure_fingerprint", lambda *_: "closure:same")
    subprocess.run(["git", "init", "-q"], check=True)
    for path in [".github/workflows/release-images.yml", *(BUILDS[n][1] for n in PYTHON_ENTRIES)]:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / path, tmp_path / path)

    def inputs_after(path: str) -> dict[str, dict]:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        with (tmp_path / path).open("a") as file:
            file.write("# generated\n")
        subprocess.run(["git", "add", "."], check=True)
        author = ["-c", "user.name=T", "-c", "user.email=t@example.invalid"]
        flags = ["-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false"]
        commit = ["git", *author, *flags, "commit", "-qm", "fix: generated"]
        subprocess.run(commit, check=True)  # noqa: S603 -- fixed Git command
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        return {name: release_bundle.build_inputs(name, head) for name in PYTHON_ENTRIES}

    first = inputs_after("plugins/hk/nora_hk/settings.py")
    assert inputs_after("plugins/hk/tests/test_settings.py") == first
    second = inputs_after("plugins/hk/nora_hk/settings.py")
    assert [name for name in first if first[name] != second[name]] == ["bridge"]
