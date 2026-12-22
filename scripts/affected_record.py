"""What the last Complete run on master recorded: the code and files each test used."""

from __future__ import annotations

import platform
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.fixture_record import FixtureUsage
if TYPE_CHECKING or __package__:
    from scripts.testmon_record import DB_NAME
else:
    from testmon_record import DB_NAME

MIGRATIONS = "nora/infra/sql/migrations/versions/"
# Every test under here reads `tests/` itself or the tree around it (the fitness functions).
META_TESTS = "tests/architecture"
# Child programs that never run this repository's Python on the host.
_DATA_PROGRAMS = frozenset({"git", "docker"})


class Executions:
    """Which test files ran which blocks of each source file, from the recorded map."""

    def __init__(self, repo: Path) -> None:
        # The classify job reads this module without the project's packages.
        from testmon.common import drop_patch_version, get_system_packages

        self.repo = repo
        self.runs: dict[str, dict[bytes, set[str]]] = {}
        url = (repo / DB_NAME).resolve().as_uri()
        with closing(sqlite3.connect(f"{url}?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT id, system_packages, python_version FROM environment")
            here = drop_patch_version(get_system_packages()), platform.python_version()
            environments = [key for key, *recorded in rows if tuple(recorded) == here]
            if len(environments) != 1:
                raise ValueError("The dependency record is from another environment")
            for path, blocks, test in db.execute(
                "SELECT DISTINCT f.filename, f.method_checksums, "
                "substr(e.test_name, 1, instr(e.test_name || '::', '::') - 1) "
                "FROM test_execution e "
                "JOIN test_execution_file_fp x ON x.test_execution_id = e.id "
                "JOIN file_fp f ON f.id = x.fingerprint_id WHERE e.environment_id = ?",
                environments,
            ):
                self.runs.setdefault(path, {}).setdefault(blocks, set()).add(test)

    def tests_of(self, path: str) -> set[str]:
        return set().union(*self.runs.get(path, {}).values())

    def changed(self, path: str) -> tuple[set[str], bool]:
        """The tests that ran a block this file no longer has, and whether its
        import-time code differs from what was recorded (unknown counts as yes)."""
        from testmon.process_code import Module, blob_to_checksums

        file = self.repo / path
        if not file.is_file():
            return self.tests_of(path), True
        blocks = Module(file.read_text(encoding="utf-8")).checksums
        # testmon appends the module body after the functions inside it.
        body, current = blocks[-1:], set(blocks)
        recorded = {blob: set(blob_to_checksums(blob)) for blob in self.runs.get(path, {})}
        tests = {test for blob, ran in recorded.items() if ran - current
                 for test in self.runs[path][blob]}
        return tests, not any(ran.issuperset(body) for ran in recorded.values())


class FixtureState:
    """What each test read and which fixtures it used, from the recorded master run."""

    def __init__(self, repo: Path, usage: FixtureUsage) -> None:
        if TYPE_CHECKING or __package__:
            from scripts.fixture_record import file_hash
        else:
            from fixture_record import file_hash

        if not usage.tests:
            raise ValueError("Fixture record is incomplete")
        if usage.unattributed:
            raise ValueError("The record holds repository reads no test owns")
        repo_wide = {test for test, reads in usage.reads.items() if reads.repo_wide}
        opaque = {
            test for test in repo_wide
            if not usage.reads[test].causes
            or any(cause.program not in _DATA_PROGRAMS for cause in usage.reads[test].causes)
        }
        current = self.current = {
            path for path, (sha, _) in usage.tests.items()
            if (repo / path).is_file() and file_hash(repo / path) == sha
        }
        # These read only what the record lists; the literal scan answers for the others.
        self.known = current - repo_wide
        # These ran only what the record lists; the others go by their imports.
        self.runs_known = current - opaque
        # These read the tree through a child process, so any path can be theirs.
        # ponytail: a repo-wide test elsewhere is found by what it names; list it here
        # if Complete catches one that a pull request skipped.
        self.tree_checks = {test for test in repo_wide if test.startswith(META_TESTS + "/")}
        self.open_readers: dict[str, set[str]] = defaultdict(set)
        self.list_readers: dict[str, set[str]] = defaultdict(set)
        for test, reads in usage.reads.items():
            for path in reads.opened:
                self.open_readers[path].add(test)
            for directory in reads.listed:
                self.list_readers[directory].add(test)
        self.users: dict[str, set[str]] = defaultdict(set)
        self.database_tests: set[str] = set()
        consumers: dict[tuple[str, str, str], set[str]] = defaultdict(set)
        for test, (_, fixtures) in usage.tests.items():
            for fixture in fixtures:
                consumers[fixture].add(test)
        for identity, (_, executed) in usage.fixtures.items():
            path, _, argname = identity
            for file in {path, *executed}:
                self.users[file].update(consumers[identity])
            if argname == "_pg_container":
                self.database_tests.update(consumers[identity])

    def readers(self, changed: list[str], entries: dict[str, set[str]]) -> set[str]:
        targets = set(self.tree_checks)
        for path in changed:
            targets.update(self.open_readers.get(path, ()))
            for directory in entries.get(path, ()):
                targets.update(self.list_readers.get(directory, ()))
        return targets

    def fixture_users(self, changed: list[str], tests: set[str]) -> set[str]:
        """The `tests` whose fixtures ran a changed file, or built a changed schema."""
        targets: set[str] = set()
        for path in changed:
            targets.update(self.users.get(path, ()))
            if path.startswith(MIGRATIONS):
                targets.update(self.database_tests)
        if targets or any(path.startswith(MIGRATIONS) for path in changed):
            # A test that merged after the record may use the same fixture.
            targets.update(tests - self.current)
        return targets & tests
