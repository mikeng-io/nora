"""Read changed paths and source blobs from Git."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


def git(root: Path, *args: str, no_match: bool = False) -> bytes:
    result = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=root,
        capture_output=True,
    )
    if result.returncode and not (no_match and result.returncode == 1):
        detail = result.stderr.decode(errors="replace").strip()
        raise ValueError(detail or f"git {args[0]} exited {result.returncode}")
    return result.stdout


@dataclass(frozen=True)
class Change:
    status: str
    before: str | None
    after: str | None
    after_mode: str


def changed_files(root: Path, base: str | None) -> list[Change]:
    """Read the index against HEAD, or HEAD against an explicit base."""
    compared = ("--cached",) if base is None else (base, "HEAD")
    raw = git(root, "diff", "--raw", "-z", "--no-renames", "-M100%", *compared, "--")
    fields = iter(raw.split(b"\0"))
    changes = []
    for header in fields:
        if not header:
            break
        _, mode, _, _, status = header.decode("ascii").split()
        path = os.fsdecode(next(fields))
        before = path if status != "A" else None
        after = os.fsdecode(next(fields)) if status[0] in "CR" else path
        changes.append(Change(status[0], before, after if status != "D" else None, mode))
    return changes


def blob(root: Path, revision: str | None, path: str) -> bytes:
    return git(root, "cat-file", "blob", f"{revision or ''}:{path}")
