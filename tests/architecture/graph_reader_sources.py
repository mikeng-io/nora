"""Load reader sources and follow script imports and literal `-m` launches."""

from __future__ import annotations

import ast
import hashlib
import io
import subprocess
import tarfile
from collections import Counter
from collections.abc import Callable
from functools import cache
from importlib.util import resolve_name
from itertools import pairwise
from pathlib import Path

from tests.architecture.graph_reader_scan import Site, _scan_modules

_ROOT = Path(__file__).resolve().parents[2]
_ROOTS = ("nora", "evals", "scripts")
SNAPSHOT_LAUNCH_REVIEW = "84204f162ba1f9d291b9cdd2e9a14d690d6a48e5"
_SNAPSHOT = "scripts.snapshot_block_equivalence"
SNAPSHOT_READ = Site(_SNAPSHOT, "_main", "9961d9d5165a913c34b2")

#: A module that got another name, and the one it had: its reads are the same reads.
RENAMED = {"nora.infra.sql.record_store": "nora.infra.sql.audit"}


def as_named_now(pins: str) -> str:
    """The pins of an older tree, with each module by the name it has now."""
    for now, before in RENAMED.items():
        pins = pins.replace(f'"{before}"', f'"{now}"')
    return pins


def _literal_module_launches(tree: ast.Module) -> set[str]:
    return {
        argument.value
        for node in ast.walk(tree) if isinstance(node, (ast.List, ast.Tuple))
        for flag, argument in pairwise(node.elts)
        if isinstance(flag, ast.Constant) and flag.value == "-m"
        and isinstance(argument, ast.Constant) and isinstance(argument.value, str)
    }


def _script_dependencies(module: str, tree: ast.Module) -> set[str]:
    names = _literal_module_launches(tree)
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


def snapshot_launch_discoveries(
    current: dict[Site, dict], old: dict[Site, dict], load: Callable[[str], str | None],
) -> Counter[Site]:
    sites = Counter({site: row["count"] for site, row in current.items()
                     if row.get("scanner_discovery") == SNAPSHOT_LAUNCH_REVIEW and site not in old})
    if sites:
        assert sites == Counter({SNAPSHOT_READ: 1})
        runner, snapshot = load("evals.runner_cli"), load(_SNAPSHOT)
        assert runner and _SNAPSHOT in _literal_module_launches(ast.parse(runner))
        prior = Site(_SNAPSHOT, "_main", "080816a0bed0d8ad7e6c")
        assert snapshot and _scan_modules({_SNAPSHOT: ast.parse(snapshot)}) == Counter({prior: 1})
    return sites


def _reader_modules(sources: dict[str, str]) -> dict[str, ast.Module]:
    available = {name: ast.parse(source, filename=name.replace(".", "/") + ".py")
                 for name, source in sources.items()}
    for name, tree in available.items():
        # One text parses to one tree, and hashing it costs far less than dumping the tree.
        tree._scan_digest = hashlib.blake2b(sources[name].encode(), digest_size=16).hexdigest()
    selected = {name for name in available if not name.startswith("scripts.")
                or name == "scripts.__init__"}
    scripts = {name for name in available if name.startswith("scripts.")}
    scanned = set()
    while frontier := selected - scanned:
        roots = set().union(*(_script_dependencies(name, available[name]) for name in frontier))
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
        timeout=120,  # A test machine downloads an old commit's files here, all at once.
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
        # A machine with the light checkout downloads an old file's text here.
        ["git", *args], cwd=root, capture_output=True, text=True, timeout=30,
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


GRAPH_SCHEMA = "nora/infra/sql/cognitive_graph_schema.py"


def first_landing(
    revision: str, markers: tuple[str, ...], head: str = "HEAD", root: Path = _ROOT,
) -> bool:
    """Whether the base predates the graph, so the head's own pins are the inventory.

    Only an ancestor of the head whose history never held a pins file or the graph schema."""
    held = git(root, "log", "--full-history", "--format=%H", "-1", revision, "--", *markers)
    assert held.returncode == 0, held.stderr
    return not held.stdout.strip() and is_ancestor(revision, head, root)
