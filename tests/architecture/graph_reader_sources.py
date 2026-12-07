"""Where the reader census reads its modules from: the working tree or a Git revision."""

from __future__ import annotations

import ast
import io
import subprocess
import tarfile
from collections import Counter
from functools import cache
from importlib.util import resolve_name
from pathlib import Path

from tests.architecture.graph_reader_scan import Site, _scan_modules

_ROOT = Path(__file__).resolve().parents[2]
_ROOTS = ("nora", "evals", "scripts")


def _script_imports(module: str, tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            origin = node.module or ""
            if node.level:
                origin = resolve_name("." * node.level + origin, module.rpartition(".")[0])
            names.add(origin)
            names.update(f"{origin}.{item.name}" for item in node.names)
    return {".".join(name.split(".")[:2]) for name in names if name.startswith("scripts.")}


def _reader_modules(sources: dict[str, str]) -> dict[str, ast.Module]:
    available = {name: ast.parse(source, filename=name.replace(".", "/") + ".py")
                 for name, source in sources.items()}
    selected = {name for name in available if not name.startswith("scripts.")
                or name == "scripts.__init__"}
    scripts = {name for name in available if name.startswith("scripts.")}
    scanned = set()
    while frontier := selected - scanned:
        roots = set().union(*(_script_imports(name, available[name]) for name in frontier))
        selected.update(name for name in scripts if ".".join(name.split(".")[:2]) in roots)
        scanned.update(frontier)
    return {name: tree for name, tree in available.items() if name in selected}


@cache
def reader_source_modules(root: Path) -> dict[str, tuple[str, ast.Module]]:
    sources = {
        ".".join(path.relative_to(root).with_suffix("").parts): path.read_text()
        for package in _ROOTS
        for path in sorted((root / package).rglob("*.py"))
    }
    return {name: (sources[name], tree) for name, tree in _reader_modules(sources).items()}


def _scan_tree(
    root: Path, *, guarded: Counter[Site] | None = None,
    unresolved_sql: Counter[Site] | None = None,
) -> Counter[Site]:
    modules = {name: tree for name, (_, tree) in reader_source_modules(root).items()}
    return _scan_modules(modules, guarded=guarded, unresolved_sql=unresolved_sql)


@cache
def _scan_revision(revision: str) -> Counter[Site]:
    archive = subprocess.run(  # noqa: S603 — the revision is a verified Git commit.
        ["git", "archive", revision, *_ROOTS],
        cwd=_ROOT,
        check=True,
        capture_output=True,
        timeout=20,
    ).stdout
    sources = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        for member in files.getmembers():
            path = Path(member.name)
            if not member.isfile() or path.suffix != ".py":
                continue
            stream = files.extractfile(member)
            assert stream is not None
            with stream:
                module = ".".join(path.with_suffix("").parts)
                sources[module] = stream.read().decode()
    return _scan_modules(_reader_modules(sources))


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 — fixed Git subcommands over resolved commits.
        ["git", *args], cwd=root, capture_output=True, text=True, timeout=10,
    )


def is_ancestor(ancestor: str, revision: str, root: Path = _ROOT) -> bool:
    result = git(root, "merge-base", "--is-ancestor", ancestor, revision)
    assert result.returncode in {0, 1}, result.stderr
    return result.returncode == 0


def bootstrap_fallback(
    revision: str, pinned: tuple[str, ...], bootstrap: str, root: Path = _ROOT,
) -> bool:
    """Whether a base without the pins file takes the bootstrap inventory.

    Only a descendant of the bootstrap commit whose history never held a pinned
    file qualifies; a base that once carried the pins and lost them has none.
    """
    held = git(root, "log", "--full-history", "--format=%H", "-1", revision, "--", *pinned)
    assert held.returncode == 0, held.stderr
    return not held.stdout.strip() and is_ancestor(bootstrap, revision, root)
