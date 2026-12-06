"""Where the reader census reads its modules from: the working tree or a Git revision."""

from __future__ import annotations

import ast
import io
import subprocess
import tarfile
from collections import Counter
from functools import cache
from pathlib import Path

from tests.architecture.graph_reader_scan import Site, _scan_modules

_ROOT = Path(__file__).resolve().parents[2]


def _scan_tree(
    root: Path, *, guarded: Counter[Site] | None = None,
    unresolved_sql: Counter[Site] | None = None,
) -> Counter[Site]:
    modules = {}
    for package in ("nora", "evals"):
        for path in sorted((root / package).rglob("*.py")):
            module = ".".join(path.relative_to(root).with_suffix("").parts)
            modules[module] = ast.parse(path.read_text(), filename=str(path))
    return _scan_modules(modules, guarded=guarded, unresolved_sql=unresolved_sql)


@cache
def _scan_revision(revision: str) -> Counter[Site]:
    archive = subprocess.run(  # noqa: S603 — the revision is a verified Git commit.
        ["git", "archive", revision, "nora", "evals"],
        cwd=_ROOT,
        check=True,
        capture_output=True,
        timeout=20,
    ).stdout
    modules = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        for member in files.getmembers():
            path = Path(member.name)
            if not member.isfile() or path.suffix != ".py":
                continue
            stream = files.extractfile(member)
            assert stream is not None
            with stream:
                module = ".".join(path.with_suffix("").parts)
                modules[module] = ast.parse(stream.read(), filename=member.name)
    return _scan_modules(modules)
