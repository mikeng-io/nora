"""Select the tests a git diff reaches: a path that nothing reaches runs nothing.

What each kind of path reaches: docs/engineering/test-selection.md. The CLI prints
ALL, NONE or space-separated pytest targets; empty stdout means selection failed.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import importlib.util
import keyword
import os
import re
import sqlite3
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING or __package__:
    from scripts import affected_fixtures, affected_names
    from scripts.affected_fixtures import TestDependencies, collectible, imported_names, module_name
    from scripts.affected_record import DB_NAME, META_TESTS, MIGRATIONS, Executions, FixtureState
    from scripts.testmon_record import compatible, dep_hash
else:
    import affected_fixtures
    import affected_names
    from affected_fixtures import TestDependencies, collectible, imported_names, module_name
    from affected_record import DB_NAME, META_TESTS, MIGRATIONS, Executions, FixtureState
    from testmon_record import compatible, dep_hash

ROOT = Path(__file__).resolve().parents[1]

# The output contract (module docstring): ALL = run everything, NONE = a rule
# found nothing reads this diff, otherwise a list of targets. EMPTY is none of
# them and means failure.
ALL = "ALL"
NONE = "NONE"

_LOCAL_ACTIONS = ".github/actions/"

# Code trees whose `.md` is not documentation for selection purposes. A `nora/`
# non-`.py` file is loaded at a computed path, so only its recorded readers narrow it.
_CODE_TREE_PREFIXES = ("nora/", "evals/", "scripts/", _LOCAL_ACTIONS)

# Files that change the interpreter, the packages or the runner every test uses.
# Images, Compose files, workflows and hooks reach only the tests that read them.
_ALWAYS_ALL_PATHS = frozenset({
    "pyproject.toml", "uv.lock", ".python-version", "Makefile", "alembic.ini",
})
_ALWAYS_ALL_PREFIXES = (_LOCAL_ACTIONS,)

# Whole-directory docs trees: a data file under them is looked up in the scan.
_DOCS_TREE_PREFIXES = ("docs/",)
_DATA_EXTENSIONS = frozenset({".md", ".txt", ".json", ".toml", ".yaml", ".yml"})

# tests/architecture/test_doc_references_resolve.py scans every tracked `.md`
# (`git ls-files "*.md"`), so it reads any doc. The scan finds it too; naming
# it keeps the floor if that test ever changes how it enumerates.
_ANY_MD_READER = "tests/architecture/test_doc_references_resolve.py"

# These take document paths as sample input, or read only code from git history,
# so a change of documents alone cannot turn them red.
_NOT_DOCUMENT_READERS = frozenset({
    "tests/test_affected_tests.py",
    "tests/architecture/test_graph_query_reader_base.py",
})

# The checks of the text itself. A pull request of text alone runs these in `contracts`, and so
# does a release's, which changes only the version and the changelog.
TEXT_CHECKS = (
    "tests/architecture/test_agent_skills.py",
    "tests/architecture/test_contribution_content.py",
    "tests/architecture/test_contribution_conventions.py",
    "tests/architecture/test_decision_index_ids_are_unique.py",
    "tests/architecture/test_decision_index_tests_exist.py",
    "tests/architecture/test_design_is_design.py",
    "tests/architecture/test_doc_references_resolve.py",
    "tests/architecture/test_documents.py",
    "tests/architecture/test_eval_case_review_is_cross_vendor.py",
    "tests/architecture/test_eval_cases_are_proven.py",
    "tests/architecture/test_generated_docs.py",
    "tests/architecture/test_postgres_image_is_pinned.py",
    "tests/architecture/test_pr_carries_what_its_diff_needs.py",
    "tests/architecture/test_pr_text_before_posting.py",
    "tests/architecture/test_pr_triage.py",
    "tests/architecture/test_profile_vocabulary.py",
    "tests/architecture/test_release_config_matches_the_repo.py",
    "tests/architecture/test_release_plan.py",
    "tests/architecture/test_root_docs_are_instructions.py",
    "tests/test_architecture_doc.py",
    "tests/test_docs.py",
    "tests/unit/test_issue_triage.py",
)

_TRAVERSAL_CALLS = frozenset(
    {"glob", "rglob", "iglob", "iterdir", "walk", "listdir", "scandir"},
)
_MAX_LITERAL = 200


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
        removed: Iterable[str] = (), base: str | None = None,
    ) -> None:
        super().__init__(paths)
        self.base = base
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
        return ChangedPaths(paths, base=base)
    before = set(_git(repo, "ls-tree", "-r", "-z", "--name-only", base, nul=True))
    common = _entry_directories(before) & _entry_directories((before - removed) | added)
    entries: dict[str, set[str]] = {}
    for path in added | removed:
        changed = entries[path] = set()
        for parent in PurePosixPath(path).parents:
            changed.add(parent.as_posix())
            if parent in common:
                break
    return ChangedPaths(paths, entries=entries, removed=removed, base=base)


def git_changed_paths(
    repo: Path, base: str, *, head: str = "HEAD", include_worktree: bool = False,
) -> ChangedPaths:
    """The paths that differ between `head` and `base`'s merge-base with it.

    `include_worktree` adds staged, unstaged and untracked files; `make gate` needs them.
    """
    # Without --no-renames git drops the old side of a rename; -z keeps non-ASCII names.
    merge_base = _git(repo, "merge-base", base, head)[0]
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
                merge_base, head, nul=True)
    return _changes(repo, merge_base, diff, set())


# --- the reader scan --------------------------------------------------------


@dataclass(frozen=True)
class _TestFacts:
    literals: frozenset[str]
    traverses: bool
    imports: frozenset[str]
    loads: frozenset[str]
    tree: ast.Module | None  # Kept for the few files whose fixtures are read.
    parsed: bool = True


def _joined_path_suffix(node: ast.expr) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        tail = node.right
        if isinstance(tail, ast.Constant) and isinstance(tail.value, str):
            return "/".join(part for part in (_joined_path_suffix(node.left), tail.value) if part)
    return ""


@cache  # A selection asks about every test file, and this suite selects many times.
def _facts_of(source: str, rel: str = "") -> _TestFacts:
    tree = ast.parse(source)
    nodes = list(ast.walk(tree))
    ignored = affected_fixtures.docstring_ids(nodes) | affected_fixtures.hook_literal_ids(tree, rel)
    literals: set[str] = set()
    traverses = False
    for node in nodes:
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
    imports = imported_names(nodes, rel)
    return _TestFacts(
        frozenset(literals), traverses, frozenset(imports),
        affected_fixtures.loaded_by_name(nodes),
        tree if affected_fixtures.keeps_tree(rel) else None,
    )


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
                frozenset({"*.md", "*.json", "*.toml"}), True, frozenset(), frozenset(),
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


# --- classification ---------------------------------------------------------


def _stays_all(path: str) -> bool:
    """Whether this file changes the environment, the runner or the fixtures of every test."""
    name = path.rsplit("/", 1)[-1]
    return (
        path in _ALWAYS_ALL_PATHS
        or path.startswith(_ALWAYS_ALL_PREFIXES)
        or path == "conftest.py"
        or (name == "conftest.py" and path.startswith("tests/"))
    )


def needs_record(path: str) -> bool:
    """Production Python and test helpers need recorded dependencies."""
    return path.endswith(".py") and not _stays_all(path) and not (
        path.startswith("tests/") and collectible(path)
    )


def _executions(repo: Path) -> Executions | None:
    """The recorded map read-only, or None if it is missing or does not match."""
    if not (repo / DB_NAME).is_file() or not compatible(repo):
        return None
    try:
        return Executions(repo)
    except (OSError, ValueError, sqlite3.Error):
        return None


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


def text_only(paths: list[str], repo: Path = ROOT) -> bool:
    """Whether a change is text for people and agents, which no running code reads."""
    return bool(paths) and all(
        path.endswith(".md") and not path.startswith("plugins/") and _is_doc_or_data(path, repo)
        for path in paths
    )


def page_tests(selected: list[str], paths: list[str], repo: Path = ROOT) -> list[str]:
    """The tests recorded opening one of these pages or listing the folder of a new one, and
    those `selected` that the record does not know. Never a text check."""
    state = _fixture_state(repo)
    changes = paths if isinstance(paths, ChangedPaths) else ChangedPaths(paths)
    # Hundreds of tests list the root for other files. The text checks read its pages.
    entries = {path: folders - {"."} for path, folders in changes.entries.items()}
    readers = state.readers(paths, entries) - state.tree_checks
    readers |= {test for path in paths for test in state.open_readers.get(path, ())}
    found = readers | (set(selected) - state.current)
    return sorted(test for test in found - set(TEXT_CHECKS) if (repo / test).exists())


def _importable(path: str) -> bool:
    """Whether an import statement can name this file; `deploy/x-bridge/entry.py` has no name."""
    return all(part.isidentifier() for part in path.removesuffix(".py").split("/"))


def _validated_graph(
    repo: Path, paths: list[str], scan: dict[str, _TestFacts],
) -> dict[str, set[str]]:
    try:
        graph = _import_graph(repo)
    except Exception as exc:
        raise RuntimeError("import graph could not be built") from exc
    if any(collectible(rel) and module_name(rel) not in graph for rel in scan):
        raise RuntimeError("collectible module missing from import graph")
    if any(_importable(path) and module_name(path) not in graph for path in paths):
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


def _reached(
    repo: Path, paths: list[str], python_paths: list[str], scan: dict[str, _TestFacts],
    state: FixtureState | None, changes: ChangedPaths,
) -> set[str]:
    """The tests that read `paths` or `python_paths`, ran them, or import what they define."""
    changed = paths + python_paths
    if any(path.endswith(".py") for path in changed) and any(
        not facts.parsed for facts in scan.values()
    ):
        raise RuntimeError("test imports could not be parsed")
    graph_paths = [path for path in python_paths if path not in changes.removed]
    graph = _validated_graph(repo, graph_paths, scan) if python_paths else None
    dependencies = TestDependencies(
        {path: facts.tree for path, facts in scan.items() if facts.tree is not None},
        {path: facts.imports for path, facts in scan.items()},
        {path: facts.loads for path, facts in scan.items()},
        graph,
    )
    targets: set[str] = set()
    known: set[str] = set()
    if state is not None:
        known = state.known
        targets.update(state.readers(changed, changes.entries) & dependencies.tests)
    if state is not None and graph is not None:
        ran, files = _runners(repo, python_paths, dependencies, graph, state, changes.base)
        targets.update(ran & dependencies.tests)
        targets.update(state.fixture_users(sorted(files), dependencies.tests))
    for path in changed:
        if path.endswith(".py") and path.startswith("tests/") and (
            state is None or graph is None or collectible(path) or path not in python_paths
        ):
            targets.update(dependencies.tests_reaching(module_name(path)))
    for path in changed:
        # A file no import can name is loaded by its path, and a cached load reads no source.
        answered = known if not path.endswith(".py") or _importable(path) else set()
        migration = path.startswith(MIGRATIONS)
        document = _is_doc_or_data(path, repo)
        for reader, facts in scan.items():
            reads_migration_directory = migration and facts.traverses and any(
                _normalise_literal(raw) == MIGRATIONS.rstrip("/") for raw in facts.literals
            )
            if reader != path and (
                reads_migration_directory or _reads(facts, path, loose=not path.endswith(".py"))
            ):
                reached = dependencies.readers_of(reader)
                if document and reader in dependencies.tests:
                    # A test that borrows a helper from another test does not read its documents.
                    # One the record does not know may.
                    reached = {reader} | (reached - state.current if state else reached)
                targets.update(reached - answered)
    return targets


def _runners(
    repo: Path, python_paths: list[str], dependencies: TestDependencies,
    graph: dict[str, set[str]], state: FixtureState, base: str | None,
) -> tuple[set[str], set[str]]:
    """The tests a changed name reaches, and the files whose every user counts."""
    production = any(not path.startswith("tests/") for path in python_paths)
    executions = _executions(repo)
    if executions is None and production:
        raise RuntimeError("no usable dependency record")
    tests: set[str] = set()
    files = {path for path in python_paths if path.startswith(MIGRATIONS)}
    through: set[str] = set()

    def wide(path: str) -> None:
        """Every test that ran the file or imports it, and the runs of the modules that do."""
        files.add(path)
        if path.startswith("tests/"):
            tests.update(dependencies.readers_of(path))
            return
        importing, users = _import_users(repo, module_name(path), dependencies, graph)
        tests.update(importing)
        for file in (path, *users):
            tests.update(executions.tests_of(file) if executions else ())

    def importers(path: str) -> list[str]:
        found = {_module_file(repo, module)
                 for module in dependencies.importers.get(module_name(path), ())}
        return sorted(file for file in found if file)

    for path in python_paths:
        if not path.startswith("tests/"):
            tests.update(dependencies.tests_reaching(module_name(path)) - state.runs_known)
        old, new = _source_at(repo, base, path), _source(repo, path)
        if old is None or new is None:
            wide(path)
            continue
        reached = affected_names.reach(
            path, old, new, read=lambda file: _source(repo, file), importers=importers,
            is_test=lambda file: file in dependencies.tests,
        )
        tests.update(reached.tests)
        for file in reached.whole:
            wide(file)
        for file, functions in reached.functions.items():
            through |= state.tests_through_fixtures(file, functions)
            if executions:
                tests.update(executions.tests_running(file, functions))
            for function in functions:
                tests.update(state.fixtures.get((file, function), ()))
                if function.startswith("pytest_"):  # Pytest calls a hook for every test.
                    tests.update(dependencies.conftest_tests.get(file, ()))
    if through:  # A test that merged after the record may use the same fixture.
        tests |= through | (dependencies.tests - state.current)
    return tests, files


def _source(repo: Path, path: str) -> str | None:
    file = repo / path
    return file.read_text(encoding="utf-8") if file.is_file() else None


def _source_at(repo: Path, base: str | None, path: str) -> str | None:
    """The file before the change; None when there was none or the base is not known."""
    if base is None:
        return None
    shown = subprocess.run(  # noqa: S603 - fixed git argv, repo-local
        ["git", "show", "--end-of-options", f"{base}:{path}"],  # noqa: S607
        cwd=repo, capture_output=True, check=False, timeout=60,
    )
    return None if shown.returncode else shown.stdout.decode()


def _module_file(repo: Path, module: str) -> str | None:
    """The module's file. A fixture is a node of its own in the graph, below its conftest."""
    parts = module.split(".")
    for name in ("/".join(parts), "/".join(parts[:-1])):
        for file in (f"{name}.py", f"{name}/__init__.py"):
            if name and (repo / file).is_file():
                return file
    return None


def _import_users(
    repo: Path, module: str, dependencies: TestDependencies, graph: dict[str, set[str]],
) -> tuple[set[str], set[str]]:
    """The tests that import `module`'s names, and the production files that do."""
    # One step through production code, plus the packages that re-export the names.
    tests: set[str] = set()
    files: set[str] = set()
    seen, pending = {module}, [module]
    while pending:
        current = pending.pop()
        package = f"{current.replace('.', '/')}/__init__.py"
        for importer in dependencies.importers.get(current, set()) - seen:
            if importer in dependencies.conftest_modules or importer.startswith("tests."):
                tests.update(dependencies.tests_reaching(importer))
            elif current == module or (
                # Loading a submodule runs its package too; only an import uses a re-export.
                (repo / package).is_file() and current in graph.get(importer, ())
            ):
                seen.add(importer)
                pending.append(importer)
                stem = importer.replace(".", "/")
                files.update((f"{stem}.py", f"{stem}/__init__.py"))
    return tests, files


def _fixture_state(repo: Path) -> FixtureState:
    if TYPE_CHECKING or __package__:
        from scripts.fixture_record import RECORD_NAME, FixtureUsage
    else:
        from fixture_record import RECORD_NAME, FixtureUsage
    return FixtureState(repo, FixtureUsage.read(repo / RECORD_NAME, dep_hash(repo)))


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
    state = None
    if testmon and not any(_stays_all(path) for path in changed):
        try:
            state = _fixture_state(repo)
        except FileNotFoundError:
            pass  # Only documents, tests and their data can be answered without it.
        except (OSError, ValueError):
            return ALL
    for path in changed:
        skill_document = _agent_skill_document(path, repo)
        if skill_document is not None:
            targets.add("tests/architecture/test_agent_skills.py")
            path = skill_document
        elif path.startswith(".claude/skills/"):
            return ALL
        if _stays_all(path):
            return ALL
        if path.startswith("nora/") and not path.endswith(".py") and (
            state is None or not state.open_readers.get(path)
        ):
            return ALL
        if testmon and state is None and not (
            path.endswith(".md") or _is_doc_or_data(path, repo)
            or (path.startswith("tests/") and not needs_record(path))
        ):
            return ALL
        if needs_record(path):
            if testmon:
                python_paths.append(path)
            elif path.startswith("tests/"):
                paths.append(path)
            continue
        if path.startswith("tests/") and collectible(path):
            if (repo / path).is_file():
                targets.add(path)
            elif state is None:
                return ALL
            if state is None:
                targets.add(META_TESTS)
        if path.endswith(".md"):
            targets.add(_ANY_MD_READER)
        paths.append(path)
    if paths or python_paths:
        try:
            scan = _scan_tests(repo)
            targets.update(_reached(repo, paths, python_paths, scan, state, changes))
        except (OSError, ValueError, SyntaxError, RuntimeError):
            return ALL
    if all(_is_doc_or_data(path, repo) for path in changed):
        targets -= _NOT_DOCUMENT_READERS
    if META_TESTS in targets:
        targets = {t for t in targets if not t.startswith(META_TESTS + "/")}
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
                                           entries=changed.entries, removed=changed.removed,
                                           base=changed.base)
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
