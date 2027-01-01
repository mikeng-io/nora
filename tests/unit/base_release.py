"""The publisher and the host's wrapper as they are on the branch this one goes to."""

from __future__ import annotations

import contextlib
import importlib.util
import subprocess
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _file(revision: str, path: str) -> str:
    return subprocess.check_output(  # noqa: S603 -- fixed Git command
        ["git", "show", f"{revision}:{path}"], cwd=ROOT, text=True)


def base_script(name: str, revision: str, directory: Path) -> ModuleType:
    path = directory / f"{name}.py"
    path.write_text(_file(revision, f"scripts/{name}.py"))
    spec = importlib.util.spec_from_file_location(f"base_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def base_bundler(revision: str, directory: Path) -> Iterator[tuple[ModuleType, str]]:
    """Its publisher, which reads the Compose files of OVERLAYS where it stands, and its model."""
    bundler = base_script("release_bundle", revision, directory)
    for overlay in bundler.OVERLAYS.values():
        (directory / overlay).parent.mkdir(parents=True)
        (directory / overlay).write_text(_file(revision, overlay))
    with contextlib.chdir(directory):
        yield bundler, _file(revision, "docker-compose.yml")


def base_wrapper(revision: str, manifest: dict, directory: Path) -> ModuleType:
    """Its wrapper. One from before the role groups refuses them, and the one that knows them is
    installed before a release that names them."""
    wrapper = base_script("komodo_deploy", revision, directory)
    if isinstance(wrapper.COHORT["nora"], str):
        with pytest.raises(ValueError, match="invalid pinned image"):
            wrapper.expected_images(manifest)
        wrapper = base_script("komodo_deploy", "HEAD", directory)
    return wrapper


def allow_role_grouped_images(old: dict, new: dict, before: dict, manifest: dict) -> None:
    """The image and what starts each service in it, and nothing else of the service."""
    if before["services"]["nora"] == manifest["services"]["nora"]:
        return
    for name, image in manifest["services"].items():
        assert new[name]["image"] == image
        for part in ("image", "entrypoint", "command", "working_dir"):
            old[name].pop(part, None)
            new[name].pop(part, None)
