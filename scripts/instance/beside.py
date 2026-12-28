"""What the release wrapper asks of this package: bring the agents beside the first to a release,
and leave here what `nora instance` adds another one with."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from .cli import INSTALLED, INSTALLED_COMPOSE, bring_all, tell_failed
from .record import FOLDER, Installation
from .release import Release


def bring_added_agents(manifest: dict[str, Any], root: Path, project: str, control: Path,
                       compose: Path) -> list[str]:
    """Bring each to this release, whatever became of the first, and answer who failed."""
    there = sorted((root / FOLDER).glob("*/instance.json"))
    if not there:
        return []
    if not os.access(root / FOLDER, os.W_OK):
        print(f"FAILED: {root / FOLDER} is read-only here, so no added agent was brought to this "
              "release: let Periphery write it (docs/operations/instances.md)", file=sys.stderr)
        return [one.parent.name for one in there]
    home = Installation(root=root, project=project, compose=compose.resolve(), control=control,
                        manifest=manifest)
    failed = bring_all(home, Release(home))
    tell_failed(failed)
    return failed


def keep_installed(root: Path, project: str, control: Path, compose: Path) -> None:
    """This host's folder and project, and the release that runs, whose file holds no credential."""
    told = json.dumps({"root": str(root), "project": project})
    for name, text in ((INSTALLED_COMPOSE, compose.read_text()), (INSTALLED, told)):
        temporary = control / f".{name}.new"
        temporary.write_text(text)
        temporary.replace(control / name)
