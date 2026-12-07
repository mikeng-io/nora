"""Select tests for a git diff from static imports, readers and recorded dependencies.

The CLI prints ALL, NONE or space-separated pytest targets. An empty result
on stdout means selection failed. Required records and unresolved paths
fail closed. Unseen or edited tests widen recorded selection to their importers.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import importlib.util
import json
import keyword
import os
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING or __package__:
    from scripts import affected_fixtures
    from scripts.affected_fixtures import TestDependencies, collectible, imported_names, module_name
else:
    import affected_fixtures
    from affected_fixtures import TestDependencies, collectible, imported_names, module_name
if TYPE_CHECKING:
    from scripts.fixture_record import FixtureUsage
if TYPE_CHECKING or __package__:
    from scripts.testmon_record import compatible, dep_hash
else:
    from testmon_record import compatible, dep_hash

ROOT = Path(__file__).resolve().parents[1]

# The output contract (module docstring): ALL = run everything, NONE = a rule
# found nothing reads this diff, otherwise a list of targets. EMPTY is none of
# them and means failure.
ALL = "ALL"
NONE = "NONE"

_LOCAL_ACTIONS = ".github/actions/"

# Code trees whose `.md` is not documentation for selection purposes. `nora/`
# non-`.py` files are runtime-loaded at computed paths, so `nora/**` non-`.py`
# is ALL outright; the other trees' `.md` narrows to its readers.
_CODE_TREE_PREFIXES = ("nora/", "evals/", "scripts/", _LOCAL_ACTIONS)

# The recorded dependency map (module docstring), one SQLite file per checkout.
_TESTMON_DB = ".testmondata"

# Files that change the environment or every test, so they never narrow — no
# test needs to read them for the rule to hold.
_ALWAYS_ALL_PATHS = frozenset({
    "pyproject.toml", "uv.lock", ".python-version", "Makefile", "Dockerfile",
    "docker-compose.yml", "alembic.ini",
})
_ALWAYS_ALL_PREFIXES = (".github/workflows/", _LOCAL_ACTIONS, ".githooks/")
_MIGRATIONS = "nora/infra/sql/migrations/versions/"

# Whole-directory docs trees: a data file under them is looked up in the scan.
_DOCS_TREE_PREFIXES = ("docs/",)
_DATA_EXTENSIONS = frozenset({".md", ".txt", ".json", ".toml", ".yaml", ".yml"})

# tests/architecture/test_doc_references_resolve.py scans every tracked `.md`
# (`git ls-files "*.md"`), so it reads any doc. The scan finds it too; naming
# it keeps the floor if that test ever changes how it enumerates.
_ANY_MD_READER = "tests/architecture/test_doc_references_resolve.py"

_TRAVERSAL_CALLS = frozenset(
    {"glob", "rglob", "iglob", "iterdir", "walk", "listdir", "scandir"},
)
_MAX_LITERAL = 200

# scripts/mutations/*.json entries name the source they mutate in a `file`
# field; tests/architecture/test_mutation_tables_anchor_to_their_source.py
# opens each of those paths by that data. A change to any of them selects it.
_MUTATION_TABLES = "scripts/mutations"
_MUTATION_ANCHOR_TEST = (
    "tests/architecture/test_mutation_tables_anchor_to_their_source.py"
)

# Every test under here reads `tests/` itself or the tree around it (the
# fitness functions); a change to any test selects the whole directory.
_META_TESTS = "tests/architecture"


def generated_lfs_hook(repo: Path, path: str) -> bool:
    """Recognise only byte-exact, regular Git LFS post-hook installations."""
    name = path.removeprefix(".githooks/")
    if path != f".githooks/{name}" or name not in {"post-checkout", "post-commit", "post-merge"}:
        return False
    file = repo / path
    expected = (
        "#!/bin/sh\n"
        'command -v git-lfs >/dev/null 2>&1 || { printf >&2 "\\n%s\\n\\n" '
        f'"This repository is configured for Git LFS but \'git-lfs\' was not found on your path. '
        f"If you no longer wish to use Git LFS, remove this hook by deleting the '{name}' "
        "file in the hooks directory (set by 'core.hookspath'; "
        "usually '.git/hooks').\"; exit 2; }\n"
        f'git lfs {name} "$@"\n'
    )
    return not file.is_symlink() and file.is_file() and file.read_bytes() == expected.encode()


def _git(repo: Path, *args: str, nul: bool = False) -> list[str]:
    result = subprocess.run(  # noqa: S603 - fixed argv, repo-local git only
        ["git", *args],  # noqa: S607
        cwd=repo, capture_output=True, text=True, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "git command failed")
    sep = "\0" if nul else "\n"
    return [part for part in result.stdout.split(sep) if part]


class ChangedPaths(list[str]):
    """Git paths with their entry changes preserved for the recorded selector."""

    def __init__(
        self, paths: Iterable[str], *, entries: dict[str, set[str]] | None = None,
        removed: Iterable[str] = (),
    ) -> None:
        super().__init__(paths)
        self.entries: dict[str, set[str]] = entries if entries is not None else {}
        self.removed: frozenset[str] = frozenset(removed)


def _entry_directories(paths: Iterable[str]) -> set[PurePosixPath]:
    return {PurePosixPath("."), *(p for path in paths for p in PurePosixPath(path).parents)}


def _changes(repo: Path, base: str, diff: list[str], added: set[str]) -> ChangedPaths:
    status = dict(zip(diff[1::2], diff[::2], strict=True))
    removed = {path for path, kind in status.items() if kind == "D"} - added
    added.update(path for path, kind in status.items() if kind == "A")
    paths = sorted(status.keys() | added)
    if not (added or removed):
        return ChangedPaths(paths)
    before = set(_git(repo, "ls-tree", "-r", "-z", "--name-only", base, nul=True))
    common = _entry_directories(before) & _entry_directories((before - removed) | added)
    entries: dict[str, set[str]] = {}
    for path in added | removed:
        changed = entries[path] = set()
        for parent in PurePosixPath(path).parents:
            changed.add(parent.as_posix())
            if parent in common:
                break
    return ChangedPaths(paths, entries=entries, removed=removed)


def git_changed_paths(
    repo: Path, base: str, *, include_worktree: bool = False,
) -> ChangedPaths:
    """The paths that differ between HEAD and `base`'s merge-base with HEAD.

    With `include_worktree=True`, the diff also covers uncommitted edits
    (staged and unstaged) and untracked files — the tree as it actually
    stands, not just the tree at HEAD. `make gate` uses this: it is the final
    check on a PR, and an edit that hasn't been committed yet is still
    untested if the gate silently skips it (it must judge the working tree,
    not a stale commit). Auto selection also includes the worktree.

    `--no-renames` lists BOTH sides of a rename: by default git reports only
    the new path, and the old one (a deleted test, a moved doc) is a change
    too. `-z` keeps a non-ASCII name unquoted and so recognisable.
    """
    merge_base = _git(repo, "merge-base", base, "HEAD")[0]
    if include_worktree:
        # One ref vs none compares that commit to the working tree, which
        # covers the index (staged) and the unstaged edits on top of it, as
        # well as every commit between merge_base and HEAD.
        tracked = _git(repo, "diff", "-z", "--name-status", "--no-renames",
                       merge_base, nul=True)
        untracked = _git(repo, "ls-files", "-z", "--others",
                         "--exclude-standard", nul=True)
        return _changes(repo, merge_base, tracked, {
            path for path in untracked if not generated_lfs_hook(repo, path)
        })
    diff = _git(repo, "diff", "-z", "--name-status", "--no-renames",
                merge_base, "HEAD", nul=True)
    return _changes(repo, merge_base, diff, set())


# --- the reader scan --------------------------------------------------------


@dataclass(frozen=True)
class _TestFacts:
    literals: frozenset[str]
    traverses: bool
    imports: frozenset[str]
    tree: ast.Module
    parsed: bool = True


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def _joined_path_suffix(node: ast.expr) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        tail = node.right
        if isinstance(tail, ast.Constant) and isinstance(tail.value, str):
            return "/".join(part for part in (_joined_path_suffix(node.left), tail.value) if part)
    return ""


def _facts_of(source: str, rel: str = "") -> _TestFacts:
    tree = ast.parse(source)
    ignored = _docstring_ids(tree) | affected_fixtures.hook_literal_ids(tree, rel)
    literals: set[str] = set()
    traverses = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in ignored:
                continue
            value = node.value
            if "ls-files" in value:
                traverses = True
            if len(value) <= _MAX_LITERAL:
                literals.add(value)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            joined = _joined_path_suffix(node)
            if "/" in joined and len(joined) <= _MAX_LITERAL:
                literals.add(joined)
        elif (isinstance(node, ast.Attribute) and node.attr in _TRAVERSAL_CALLS) or (
            isinstance(node, ast.Name) and node.id in _TRAVERSAL_CALLS
        ):
            traverses = True
    imports = imported_names(ast.walk(tree), rel)
    return _TestFacts(frozenset(literals), traverses, frozenset(imports), tree)


def _scan_tests(repo: Path) -> dict[str, _TestFacts]:
    files = sorted((repo / "tests").rglob("*.py"))
    root_conftest = repo / "conftest.py"
    if root_conftest.is_file():
        files.append(root_conftest)
    facts: dict[str, _TestFacts] = {}
    for file in files:
        rel = file.relative_to(repo).as_posix()
        try:
            facts[rel] = _facts_of(file.read_text(encoding="utf-8"), rel)
        except SyntaxError:
            # A data read may still reach an unreadable test source.
            facts[rel] = _TestFacts(
                frozenset({"*.md", "*.json", "*.toml"}), True, frozenset(),
                ast.Module(body=[], type_ignores=[]), parsed=False,
            )
    return facts


def _normalise_literal(value: str) -> str:
    value = value.replace("\\", "/")
    while value.startswith(("./", "../")):
        value = value.split("/", 1)[1]
    return value.strip("/")


def _reads(facts: _TestFacts, path: str, *, loose: bool = True) -> bool:
    """Could a module with these facts open `path`? Over-approximate.

    `loose=False` keeps only the rules that NAME the file (the literal path,
    its basename, a trailing part of it) and drops the glob, traversed-directory
    and bare-extension rules. Used for a path under `tests/`: `*.py` and `.py`
    sit in a hundred modules that scan `nora/`, and counting them would select a
    dozen unrelated tests for every test edit; the tests that really scan
    `tests/` are `tests/architecture/`, selected whole.
    """
    name = path.rsplit("/", 1)[-1]
    suffix = "." + name.rsplit(".", 1)[-1] if "." in name else ""
    for raw in facts.literals:
        lit = _normalise_literal(raw)
        if not lit:
            continue
        if lit in (path, name) or path.endswith("/" + lit):
            return True
        # a subprocess run names the module, not the file: 'scripts.release_plan'
        if path.endswith(".py") and lit == path[:-3].replace("/", "."):
            return True
        if not loose:
            continue
        if any(c in lit for c in "*?["):
            # a bare `*` or `**` names nothing: it matches every path
            if not re.sub(r"[*?\[\]/]", "", lit):
                continue
            if (fnmatch.fnmatch(name, lit) or fnmatch.fnmatch(path, lit)
                    or fnmatch.fnmatch(path, lit.removeprefix("**/"))):
                return True
        elif (facts.traverses and path.startswith(lit + "/")) or lit == suffix:
            return True
    return False


def _import_graph(repo: Path) -> dict[str, set[str]]:
    """The repo's whole import graph in ONE resolution pass (grimp, the same
    resolver import-linter runs): module -> the modules it imports, for every
    `.py` — production and tests. The selector supplies package-parent edges
    alongside the test and fixture dependencies.
    """
    files = [
        f for f in repo.rglob("*.py")
        if ".git" not in f.parts and ".venv" not in f.parts
    ]
    roots: set[str] = set()
    for file in files:
        parts = file.relative_to(repo).parts
        if len(parts) > 1 and parts[0].isidentifier() and not keyword.iskeyword(parts[0]):
            roots.add(parts[0])
    try:
        import grimp
        # grimp finds packages through sys.path AND merges namespace-package
        # portions: another checkout's `tests/` on the path would merge into
        # this repo's, so the build sees only this repo. Its own cache must
        # not serve another checkout's modules for a shared root name either.
        old_path = sys.path
        sys.path = [str(repo)]
        # sys.modules may already hold these names — pytest itself imports
        # `tests`, which would resolve to THIS repo's tests, not the scanned
        # one's. Build against the repo's own files, then restore.
        evicted = {
            name: sys.modules.pop(name) for name in list(sys.modules)
            if name.split(".")[0] in roots
        }
        try:
            # A root no interpreter can import — stdlib-shadowed (`site`),
            # resolved elsewhere, or not a package — is skipped: no import
            # statement can name its files either.
            for root in list(roots):
                spec = importlib.util.find_spec(root)
                locations = spec.submodule_search_locations if spec else None
                if not locations or not any(
                    (repo / root).resolve() == Path(loc).resolve()
                    for loc in locations
                ):
                    roots.discard(root)
            graph = grimp.build_graph(*sorted(roots), cache_dir=None)
        finally:
            sys.path = old_path
            sys.modules.update(evicted)
    except Exception:  # noqa: BLE001 - an unbuildable graph is ALL
        raise RuntimeError("import graph could not be built") from None
    modules = set(graph.modules)
    return {
        mod: {d for d in graph.find_modules_directly_imported_by(mod)
              if d in modules}
        for mod in modules
    }


def _mutation_files(repo: Path) -> set[str]:
    """Every path named by a `file` field in `scripts/mutations/*.json`. A table
    that cannot be read raises, and `main` turns that into ALL."""
    files: set[str] = set()
    for table in sorted((repo / _MUTATION_TABLES).glob("*.json")):
        entries = json.loads(table.read_text(encoding="utf-8"))
        files.update(
            entry["file"] for entry in entries
            if isinstance(entry, dict) and isinstance(entry.get("file"), str)
        )
    return files


# --- classification ---------------------------------------------------------


def _stays_all(path: str) -> bool:
    """Environment/build files that can change every test's result (module
    docstring's "stays ALL" list); any `conftest.py` anywhere qualifies."""
    name = path.rsplit("/", 1)[-1]
    return (
        path in _ALWAYS_ALL_PATHS
        or path.startswith(_ALWAYS_ALL_PREFIXES)
        or name in {"conftest.py", "Dockerfile"}
        or name.startswith("Dockerfile.")
        or name.endswith(".Dockerfile")
    )


def needs_record(path: str) -> bool:
    """Production Python and test helpers need recorded dependencies."""
    return path.endswith(".py") and not _stays_all(path) and not (
        path.startswith("tests/") and collectible(path)
    )


def _testmon_targets(repo: Path) -> set[str] | None:
    """Collect recorded selections read-only, or return None if unavailable."""
    if not (repo / _TESTMON_DB).is_file():
        return None
    if not compatible(repo):
        return None
    try:
        done = subprocess.run(
            [
                sys.executable, "-m", "pytest", "-q", "--collect-only", "tests",
                "--testmon", "--testmon-nocollect", "--testmon-forceselect",
            ],
            cwd=repo, capture_output=True, text=True, check=False, timeout=300,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode:
        return None
    files = set()
    for line in done.stdout.splitlines():
        file = line.split("::", 1)[0].strip()
        if file.endswith(".py"):
            files.add(file)
    return files


def _fetch_record(repo: Path, *, fixtures: bool = False) -> str:
    """Try the shared artifact store for a matching record; fail closed."""
    command = "fetch-fixtures" if fixtures else "fetch"
    arguments = [sys.executable, "-m", "scripts.testmon_record", command, "--repo"]
    try:
        done = subprocess.run(  # noqa: S603 - this interpreter, repo script
            [*arguments, str(repo.resolve())],
            cwd=ROOT,
            capture_output=True, text=True, check=False, timeout=180,
        )
    except (OSError, subprocess.SubprocessError):
        return "unavailable (fetch failed)"
    if done.returncode:
        return "unavailable (no matching artifact)"
    return "fetched"


def _agent_skill_document(path: str, repo: Path) -> str | None:
    """Resolve only the repository's one-copy agent-skill directory links."""
    parts = Path(path).parts
    if len(parts) != 3 or parts[:2] != (".claude", "skills"):
        return None
    link = repo / path
    document = repo / ".agents" / "skills" / parts[2] / "SKILL.md"
    try:
        if (link.is_symlink()
                and os.readlink(link) == f"../../.agents/skills/{parts[2]}"
                and document.is_file()
                and document.resolve().is_relative_to(repo.resolve())):
            return document.relative_to(repo).as_posix()
    except (OSError, RuntimeError):
        pass
    return None


def _is_doc_or_data(path: str, repo: Path = ROOT) -> bool:
    """A documentation or data file outside the code trees, so one that the
    reader scan can answer for."""
    if _agent_skill_document(path, repo) is not None:
        return True
    if path.startswith(_CODE_TREE_PREFIXES):
        return False
    if path.startswith("tests/"):
        return Path(path).name == "README.md" and not path.startswith("tests/fixtures/")
    if path.endswith(".md"):
        return True
    ext = "." + path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else ""
    return path.startswith(_DOCS_TREE_PREFIXES) and ext in _DATA_EXTENSIONS


def _validated_graph(
    repo: Path, paths: list[str], scan: dict[str, _TestFacts],
) -> dict[str, set[str]]:
    try:
        graph = _import_graph(repo)
    except Exception as exc:
        raise RuntimeError("import graph could not be built") from exc
    if any(collectible(rel) and module_name(rel) not in graph for rel in scan):
        raise RuntimeError("collectible module missing from import graph")
    if any(not path.startswith(_MIGRATIONS) and module_name(path) not in graph for path in paths):
        raise RuntimeError("changed module missing from import graph")
    known = graph.keys() | {module_name(path) for path in scan}
    for name in {name for facts in scan.values() for name in facts.imports} - known:
        relative = name.replace(".", "/")
        for root in (repo, repo / "src"):
            location = root / relative
            # macOS may resolve a from-import's class name to a lower-case module.
            if any(
                file.is_file() and file.name in os.listdir(file.parent)
                for file in (location.with_suffix(".py"), location / "__init__.py")
            ):
                raise RuntimeError(f"unresolved repo import: {name}")
    return graph


def _static_targets(
    repo: Path, paths: list[str], python_paths: list[str], scan: dict[str, _TestFacts],
    fixture_state: _FixtureState | None, changes: ChangedPaths,
) -> set[str]:
    if (python_paths or any(path.endswith(".py") for path in paths)) and any(
        not facts.parsed for facts in scan.values()
    ):
        raise RuntimeError("test imports could not be parsed")
    graph_paths = [path for path in python_paths if path not in changes.removed]
    graph = _validated_graph(repo, graph_paths, scan) if python_paths else None
    dependencies = TestDependencies(
        {path: facts.tree for path, facts in scan.items()},
        {path: facts.imports for path, facts in scan.items()},
        graph,
    )
    targets: set[str] = set()
    if fixture_state is not None:
        if python_paths:
            targets.update(fixture_state.targets(python_paths, dependencies))
        readers = fixture_state.readers(paths + python_paths, changes.entries)
        targets.update(readers & dependencies.tests)
    for path in paths + python_paths:
        migration = path.startswith(_MIGRATIONS) and path in python_paths
        if path.endswith(".py"):
            targets.update(dependencies.tests_reaching(module_name(path)))
        for reader, facts in scan.items():
            reads_migration_directory = migration and facts.traverses and any(
                _normalise_literal(raw) == _MIGRATIONS.rstrip("/") for raw in facts.literals
            )
            if reader != path and (
                reads_migration_directory or _reads(facts, path, loose=not path.endswith(".py"))
            ):
                targets.update(dependencies.readers_of(reader))
    return targets


class _FixtureState:
    """Bind master fixture evidence to current checkout bytes before selection."""

    def __init__(self, repo: Path, usage: FixtureUsage) -> None:
        if TYPE_CHECKING or __package__:
            from scripts.fixture_record import conftest_hashes, file_hash
        else:
            from fixture_record import conftest_hashes, file_hash

        @cache
        def digest(path: str) -> str | None:
            try:
                return file_hash(repo / path)
            except FileNotFoundError:
                return None

        if not usage.tests or usage.conftests != conftest_hashes(repo):
            raise ValueError("Fixture record is incomplete or its conftest inventory is stale")
        self.stale_tests = {path for path, (sha, _) in usage.tests.items() if digest(path) != sha}
        self.recorded_tests = usage.tests.keys()
        self.unattributed = bool(usage.unattributed)
        self.open_readers: dict[str, set[str]] = defaultdict(set)
        self.list_readers: dict[str, set[str]] = defaultdict(set)
        self.repo_wide_readers: set[str] = set()
        for test, reads in usage.reads.items():
            for path in reads.opened:
                self.open_readers[path].add(test)
            for directory in reads.listed:
                self.list_readers[directory].add(test)
            if reads.repo_wide:
                self.repo_wide_readers.add(test)
        self.stale_definitions: set[str] = set()
        self.execution_users: dict[str, set[str]] = defaultdict(set)
        self.definition_users: dict[str, set[str]] = defaultdict(set)
        self.stale_users: set[str] = set()
        self.database_tests: set[str] = set()
        users: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        for test, (_, fixtures) in usage.tests.items():
            if digest(test) is not None:
                for fixture in fixtures:
                    users[fixture].add(test)
        for identity, (sha, executed) in usage.fixtures.items():
            path, _, argname = identity
            current = digest(path)
            if current is None:
                raise ValueError(f"Recorded fixture definition was removed: {path}")
            if current != sha:
                self.stale_definitions.add(path)
            consumers = users[identity]
            self.definition_users[path].update(consumers)
            if argname == "_pg_container":
                self.database_tests.update(consumers)
            for file, expected in executed.items():
                self.execution_users[file].update(consumers)
                if digest(file) != expected:
                    self.stale_users.update(consumers)

    def readers(self, changed: list[str], entries: dict[str, set[str]]) -> set[str]:
        targets = set(self.repo_wide_readers)
        for path in changed:
            targets.update(self.open_readers.get(path, ()))
            for directory in entries.get(path, {PurePosixPath(path).parent.as_posix()}):
                targets.update(self.list_readers.get(directory, ()))
        return targets

    def targets(self, changed: list[str], dependencies: TestDependencies) -> set[str]:
        current_tests = dependencies.tests
        stale_tests = current_tests & self.stale_tests
        recheck = (current_tests - self.recorded_tests) | stale_tests
        targets = set(self.stale_users)
        for path in self.stale_definitions:
            if path in current_tests:
                recheck.add(path)
            elif not (path in changed and path.startswith("tests/") and needs_record(path)):
                raise ValueError(f"Recorded fixture definition is stale: {path}")
            targets.update(self.definition_users[path])
        targets.update(recheck)
        for path in recheck:
            targets.update(dependencies.tests_reaching(module_name(path)))
        for path in changed:
            targets.update(self.execution_users.get(path, ()))
            if path.startswith(_MIGRATIONS):
                targets.update(self.database_tests)
            if path.startswith("tests/"):
                targets.update(self.definition_users.get(path, ()))
        return targets


def _fixture_state(repo: Path) -> _FixtureState:
    if TYPE_CHECKING or __package__:
        from scripts.fixture_record import RECORD_NAME, FixtureUsage
    else:
        from fixture_record import RECORD_NAME, FixtureUsage
    return _FixtureState(repo, FixtureUsage.read(repo / RECORD_NAME, dep_hash(repo)))


def select(changed: list[str], repo: Path = ROOT, *, testmon: bool = True) -> list[str] | str:
    """Select git changes or a list of paths modeled as edits.

    testmon=False defers the recorded production Python class.
    """
    if not changed:
        return []
    changes = changed if isinstance(changed, ChangedPaths) else ChangedPaths(changed)
    targets: set[str] = set()
    paths: list[str] = []
    python_paths: list[str] = []
    mutated = _mutation_files(repo)
    for path in changed:
        skill_document = _agent_skill_document(path, repo)
        if skill_document is not None:
            targets.add("tests/architecture/test_agent_skills.py")
            path = skill_document
        elif path.startswith(".claude/skills/"):
            return ALL
        if _stays_all(path) or (path.startswith("nora/") and not path.endswith(".py")):
            return ALL
        if path in mutated:
            targets.add(_MUTATION_ANCHOR_TEST)
        if needs_record(path):
            if testmon:
                python_paths.append(path)
            elif path.startswith("tests/"):
                paths.append(path)
            continue
        if path.startswith("tests/") and collectible(path):
            if not (repo / path).is_file():
                return ALL
            targets.update({path, _META_TESTS})
        if path.endswith(".md"):
            targets.add(_ANY_MD_READER)
        paths.append(path)

    recorded = _testmon_targets(repo) if any(
        not path.startswith("tests/") for path in python_paths
    ) else set()
    if recorded is None:
        return ALL
    if paths or python_paths:
        try:
            scan = _scan_tests(repo)
            if python_paths:
                collectible_paths = {rel for rel in scan if collectible(rel)}
                if collectible_paths and collectible_paths <= recorded:
                    return ALL
            state = None
            if testmon:
                try:
                    state = _fixture_state(repo)
                except FileNotFoundError:
                    if python_paths:
                        return ALL
                if state is not None and state.unattributed:
                    return ALL
            targets.update(_static_targets(repo, paths, python_paths, scan, state, changes))
        except (OSError, ValueError, SyntaxError, RuntimeError):
            return ALL
    targets.update(recorded)
    if _META_TESTS in targets:
        targets = {t for t in targets if not t.startswith(_META_TESTS + "/")}
    return sorted(targets)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base", help="explicit diff base (default: HEAD for dirty work, HEAD~1 when clean)",
    )
    parser.add_argument(
        "--include-worktree", action="store_true",
        help="include staged, unstaged and untracked files with an explicit base",
    )
    parser.add_argument("--repo", type=Path, default=ROOT)
    args = parser.parse_args(argv)

    try:
        base = args.base
        if base is None:
            changed = git_changed_paths(args.repo, "HEAD", include_worktree=True)
            staged = _git(args.repo, "diff", "--cached", "-z", "--name-only",
                          "--no-renames", "HEAD", nul=True)
            if staged:
                if isinstance(changed, ChangedPaths):
                    changed = ChangedPaths(sorted(set(changed) | set(staged)),
                                           entries=changed.entries, removed=changed.removed)
                else:
                    changed = sorted(set(changed) | set(staged))
            base = "HEAD" if changed else "HEAD~1"
            if not changed:
                changed = git_changed_paths(args.repo, base, include_worktree=True)
        else:
            changed = git_changed_paths(
                args.repo, base, include_worktree=args.include_worktree,
            )
        print(f"affected_tests: base={base}; worktree="
              f"{args.include_worktree or args.base is None}", file=sys.stderr)
        needs_testmon = any(
            needs_record(path) and not path.startswith("tests/") for path in changed
        )
        if needs_testmon and not compatible(args.repo):
            print(f"affected_tests: dependency record {_fetch_record(args.repo)}",
                  file=sys.stderr)
        if changed and not any(_stays_all(path) for path in changed):
            try:
                _fixture_state(args.repo)
            except (OSError, ValueError):
                print(f"affected_tests: fixture record {_fetch_record(args.repo, fixtures=True)}",
                      file=sys.stderr)
        result = select(changed, args.repo)
    except Exception as exc:  # noqa: BLE001 - fail closed on ANY failure
        # Whatever went wrong (no git, no diff base, a bug in a rule), the
        # honest answer is "I cannot scope this": run everything, and say why
        # on stderr so it is not a silent full run.
        print(f"affected_tests: cannot select targets "
              f"({type(exc).__name__}: {exc}); falling back to ALL",
              file=sys.stderr)
        print(ALL)
        return 0

    print(ALL if result == ALL else " ".join(result) or NONE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
