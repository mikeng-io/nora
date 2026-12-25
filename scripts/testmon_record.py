"""Publish and fetch the complete suite's recorded test dependencies."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import NamedTuple, TypeVar
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
DB_NAME = ".testmondata"
RECORD_NAME = ".fixture-usage.json"
FixtureId = tuple[str, str, str]
_READ_SCHEMA = 5
_ARTIFACT_PREFIX = "testmon-data"
_FIXTURE_PREFIX = "fixture-usage"
_HASH_KEY = "nora:dep_hash"
_HEAD_KEY = "nora:head_sha"
_KEY_INPUTS = ("uv.lock", "pyproject.toml")
# Releases touch the key inputs without moving the key, so most of these are the same key.
_KEY_CHANGES = 30


def _minor(version: str) -> str:
    return ".".join(version.split(".")[:2])


def scrub_version(name: str, doc: dict) -> str | None:
    """Replace the project's own version in parsed `uv.lock` or `pyproject.toml`.

    Returns the version it replaced, or None when the file holds no string version.
    """
    if name == "pyproject.toml":
        table = doc.get("project")
    else:
        table = next((package for package in doc.get("package", [])
                      if isinstance(package, dict) and package.get("name") == "nora"), None)
    if not isinstance(table, dict) or not isinstance(table.get("version"), str):
        return None
    version = table["version"]
    table["version"] = "__release__"
    return version


def _input_digest(name: str, raw: bytes) -> bytes:
    """A key input by its parsed content without the release version, else its bytes."""
    try:
        doc = tomllib.loads(raw.decode())
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return hashlib.sha256(b"bytes\0" + raw).digest()
    scrub_version(name, doc)
    return hashlib.sha256(b"toml\0" + repr(doc).encode()).digest()


def _key(inputs: Iterable[bytes]) -> str:
    digest = hashlib.sha256()
    for name, raw in zip(_KEY_INPUTS, inputs, strict=True):
        digest.update(_input_digest(name, raw))
    digest.update(_minor(platform.python_version()).encode())
    return digest.hexdigest()[:16]


def dep_hash(repo: Path) -> str:
    """Fingerprint of the lock, project and interpreter minor version.

    The project's own version is left out, so a release commit keeps the key.
    """
    return _key((repo / name).read_bytes() for name in _KEY_INPUTS)


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(  # noqa: S603 - fixed git argv, repo-local
        ["git", *args], cwd=repo, capture_output=True, check=True, timeout=60,  # noqa: S607
    ).stdout


def _earlier_keys(repo: Path) -> Iterator[str]:
    """The keys this branch had before each of its latest dependency changes, newest first."""
    seen = {dep_hash(repo)}
    changes = _git(repo, "rev-list", "--first-parent", f"-n{_KEY_CHANGES}", "HEAD", "--",
                   *_KEY_INPUTS)
    for commit in changes.decode().split():
        key = _key(_git(repo, "show", f"{commit}^:{name}") for name in _KEY_INPUTS)
        if key not in seen:
            seen.add(key)
            yield key


def artifact_name(repo: Path) -> str:
    return f"{_ARTIFACT_PREFIX}-{dep_hash(repo)}"


def _gh(repo: Path, *args: str, binary: bool = False):
    kwargs = {} if binary else {"text": True}
    result = subprocess.run(  # noqa: S603 - fixed gh argv, repo-local
        ["gh", *args],  # noqa: S607
        cwd=repo, capture_output=True, check=False, timeout=120, **kwargs,
    )
    if result.returncode:
        err = result.stderr if binary else result.stderr.strip()
        raise RuntimeError(f"gh {' '.join(args[:2])} failed: {err}")
    return result.stdout


def _repo_name(repo: Path) -> str:
    if os.environ.get("GITHUB_REPOSITORY"):
        return os.environ["GITHUB_REPOSITORY"]
    return _gh(repo, "repo", "view", "--json", "nameWithOwner",
               "-q", ".nameWithOwner").strip()


def _provenance_ok(run: dict, repo_name: str) -> bool:
    from scripts.ci_ledger import MASTER_EVENTS, WORKFLOWS

    head = run.get("head_sha")
    return (
        run.get("status") == "completed"
        and run.get("conclusion") in ("success", "failure")
        and isinstance(head, str) and len(head) == 40
        and all(char in "0123456789abcdef" for char in head)
        and run.get("path") in WORKFLOWS
        and run.get("head_branch") == "master"
        and run.get("event") in MASTER_EVENTS
        and (run.get("head_repository") or {}).get("full_name") == repo_name
        and (run.get("repository") or {}).get("full_name") == repo_name
    )


def _in_history(repo: Path, commit: object, tip: str) -> bool:
    return isinstance(commit, str) and subprocess.run(  # noqa: S603 - fixed git argv, repo-local
        ["git", "merge-base", "--is-ancestor", "--end-of-options", commit, tip],  # noqa: S607
        cwd=repo, capture_output=True, check=False, timeout=60,
    ).returncode == 0


def master_artifacts(
    repo: Path, name: str, artifact_name: str, *, within: str | None = None,
) -> Iterator[tuple[dict, dict]]:
    """Find exact-name artifacts from completed master acceptance runs.

    `within` keeps only the runs of commits in that commit's history.
    """
    from scripts.ci_ledger import GitHubReports

    reports = GitHubReports(repo, name)
    query = urlencode({"name": artifact_name, "per_page": 100})
    pages = json.loads(_gh(
        repo, "api", f"repos/{name}/actions/artifacts?{query}", "--paginate", "--slurp",
    ))
    candidates = (
        artifact for page in pages for artifact in page["artifacts"]
        if artifact["name"] == artifact_name and not artifact["expired"]
    )
    for artifact in sorted(candidates, key=lambda item: item["created_at"], reverse=True):
        producer = artifact.get("workflow_run") or {}
        run_id = producer.get("id")
        if type(run_id) is not int or run_id < 1 or producer.get("head_branch") != "master":
            continue
        if within is not None and not _in_history(repo, producer.get("head_sha"), within):
            continue
        run = json.loads(_gh(repo, "api", f"repos/{name}/actions/runs/{run_id}"))
        if run.get("id") != run_id:
            continue
        if not _provenance_ok(run, name) or producer.get("head_sha") != run["head_sha"]:
            continue
        if not reports.complete_level(run):
            continue
        yield artifact, run


def artifact_file(repo: Path, name: str, artifact: dict, member: str) -> bytes:
    archive = _gh(repo, "api", f"repos/{name}/actions/artifacts/{artifact['id']}/zip", binary=True)
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        return bundle.read(member)


def _record_hash(db: sqlite3.Connection) -> str | None:
    row = db.execute("SELECT data FROM metadata WHERE dataid = ?", (_HASH_KEY,)).fetchone()
    return row[0] if row else None


def compatible(repo: Path) -> bool:
    """Validate a fetched record's key, while allowing locally recorded maps."""
    try:
        url = (repo / DB_NAME).resolve().as_uri()
        with closing(sqlite3.connect(f"{url}?mode=ro", uri=True)) as db:
            key = _record_hash(db)
        return key is None or key == dep_hash(repo)
    except (OSError, sqlite3.Error):
        return False


def _install(repo: Path, data: bytes, key: str, head: str) -> Path | None:
    from testmon.common import drop_patch_version, get_system_packages
    from testmon.db import DATA_VERSION

    with tempfile.TemporaryDirectory(dir=repo) as temporary:
        record = Path(temporary) / DB_NAME
        record.write_bytes(data)
        with closing(sqlite3.connect(record)) as db, db:
            if db.execute("PRAGMA user_version").fetchone()[0] != DATA_VERSION:
                return None
            if _record_hash(db) != key:
                return None
            environments = db.execute("SELECT python_version FROM environment").fetchall()
            local_python = platform.python_version()
            if len(environments) != 1 or _minor(environments[0][0]) != _minor(local_python):
                return None
            db.execute(
                "UPDATE environment SET python_version = ?, system_packages = ?",
                (local_python, drop_patch_version(get_system_packages())),
            )
            db.execute("INSERT OR REPLACE INTO metadata VALUES (?, ?)", (_HEAD_KEY, head))
            db.execute("UPDATE file_fp SET mtime = NULL")
        target = repo / DB_NAME
        record.replace(target)
        return target


def _record_artifacts(
    repo: Path, name: str, artifact_name: str, within: str | None,
) -> Iterator[tuple[dict, dict]]:
    for artifact, run in master_artifacts(repo, name, artifact_name, within=within):
        run_id = artifact["workflow_run"]["id"]
        jobs = json.loads(_gh(
            repo, "api", f"repos/{name}/actions/runs/{run_id}/jobs?per_page=100",
        ))
        if any(
            job["name"] == "complete-record" and job["conclusion"] == "success"
            for job in jobs["jobs"]
        ):
            yield artifact, run


def fetch(repo: Path, *, within: str | None = None) -> Path | None:
    """Fetch and adapt the newest matching complete master record."""
    try:
        name, key = _repo_name(repo), dep_hash(repo)
        for artifact, run in _record_artifacts(
            repo, name, f"{_ARTIFACT_PREFIX}-{key}", within,
        ):
            data = artifact_file(repo, name, artifact, DB_NAME)
            installed = _install(repo, data, key, run["head_sha"])
            if installed is not None:
                return installed
        return None
    except (OSError, RuntimeError, KeyError, ValueError, sqlite3.Error, zipfile.BadZipFile,
            subprocess.SubprocessError):
        return None


def _repo_path(value: object, *, root: bool = False, runner: bool = False) -> str:
    if root and value == ".":
        return "."
    if not isinstance(value, str) or "\\" in value or "\0" in value:
        raise ValueError("Invalid repository path in fixture record")
    forbidden = {"", ".", ".."}
    if not runner:
        forbidden.update({".git", ".venv", "site-packages"})
    if forbidden.intersection(value.split("/")):
        raise ValueError("Invalid repository path in fixture record")
    return value


def _path(value: object) -> str:
    path = _repo_path(value)
    if not path.endswith(".py"):
        raise ValueError("Invalid repository Python path in fixture record")
    return path


class RepoWideCause(NamedTuple):
    event: str
    program: str = ""
    invocation: str = ""
    file: str = ""

    @classmethod
    def decode(cls, value: object) -> RepoWideCause:
        if (not isinstance(value, list) or len(value) != 4
                or not all(isinstance(part, str) for part in value) or not value[0]):
            raise ValueError("Malformed repo-wide cause")
        event, program, invocation, file = value
        if any(char in program for char in "/\\") or program in {".", ".."}:
            raise ValueError("Invalid program in repo-wide cause")
        if invocation.startswith("-m "):
            if not all(part.isidentifier() for part in invocation[3:].split(".")):
                raise ValueError("Invalid module in repo-wide cause")
        elif invocation and invocation != "-c":
            _repo_path(invocation, runner=True)
        if file:
            _repo_path(file)
        return cls(event, program, invocation, file)


@dataclass
class RepoReads:
    listed: set[str] = field(default_factory=set)
    opened: set[str] = field(default_factory=set)
    repo_wide: bool = False
    causes: set[RepoWideCause] = field(default_factory=set)

    def update(self, other: RepoReads) -> None:
        self.listed.update(other.listed)
        self.opened.update(other.opened)
        self.repo_wide |= other.repo_wide
        self.causes.update(other.causes)

    def encode(self) -> list:
        return [
            sorted(self.listed), sorted(self.opened), self.repo_wide,
            [list(cause) for cause in sorted(self.causes)],
        ]

    @classmethod
    def decode(cls, value: object) -> RepoReads:
        if not isinstance(value, list) or len(value) != 4:
            raise ValueError("Malformed recorded reads")
        listed, opened, repo_wide, causes = value
        if not (isinstance(listed, list) and isinstance(opened, list)
                and type(repo_wide) is bool and isinstance(causes, list)):
            raise ValueError("Malformed recorded read paths")
        if repo_wide != bool(causes):
            raise ValueError("Repo-wide mark and causes disagree")
        return cls({_repo_path(path, root=True) for path in listed},
                   {_repo_path(path) for path in opened}, repo_wide,
                   set(map(RepoWideCause.decode, causes)))


def _hash(value: object) -> str:
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        raise ValueError("Invalid SHA-256 in fixture record")
    return value


def _fixture_id(value: object) -> FixtureId:
    if (not isinstance(value, list) or len(value) != 3
            or any(not isinstance(part, str) or not part for part in value)):
        raise ValueError("Invalid fixture identity")
    return _path(value[0]), value[1], value[2]


def _hashes(data: dict) -> dict[str, str]:
    return {_path(path): _hash(digest) for path, digest in data.items()}


class FixtureUsage:
    """The JSON record shared by workers, phases, shards and the selector."""

    def __init__(self) -> None:
        self.tests: dict[str, tuple[str, set[FixtureId]]] = {}
        self.fixtures: dict[FixtureId, tuple[str, dict[str, str]]] = {}
        # The functions a fixture ran, by file. A record made before these were kept has none.
        self.fixture_functions: dict[FixtureId, set[tuple[str, str]]] = {}
        self.conftests: dict[str, str] = {}
        self.reads: dict[str, RepoReads] = {}
        self.fixture_reads: dict[FixtureId, RepoReads] = {}
        self.conftest_reads: dict[str, RepoReads] = {}
        self.unattributed: dict[str, int] = {}
        self.deselected: set[str] = set()

    def _test_reads(self, test: str, fixtures: set[FixtureId]) -> RepoReads:
        reads = RepoReads()
        if test in self.reads:
            reads.update(self.reads[test])
        for fixture in fixtures & self.fixture_reads.keys():
            reads.update(self.fixture_reads[fixture])
        for parent in PurePosixPath(test).parents:
            conftest = (parent / "conftest.py").as_posix()
            if conftest in self.conftest_reads:
                reads.update(self.conftest_reads[conftest])
        return reads

    def encode(self, key: str) -> dict:
        return {
            "read_schema": _READ_SCHEMA,
            "dep_hash": key,
            "reads": {test: self._test_reads(test, fixtures).encode()
                      for test, (_, fixtures) in sorted(self.tests.items())},
            "fixture_reads": [[list(identity), reads.encode()]
                              for identity, reads in sorted(self.fixture_reads.items())],
            "conftest_reads": {path: reads.encode()
                               for path, reads in sorted(self.conftest_reads.items())},
            "unattributed": dict(sorted(self.unattributed.items())),
            "deselected": sorted(self.deselected),
            "tests": {
                path: [digest, [list(fixture) for fixture in sorted(fixtures)]]
                for path, (digest, fixtures) in sorted(self.tests.items())
            },
            "fixtures": [
                [list(fixture), digest, dict(sorted(executed.items()))]
                for fixture, (digest, executed) in sorted(self.fixtures.items())
            ],
            "fixture_functions": [
                [list(fixture), sorted(map(list, ran))]
                for fixture, ran in sorted(self.fixture_functions.items())
            ],
            "conftests": dict(sorted(self.conftests.items())),
        }

    @classmethod
    def decode(cls, data: dict, key: str) -> FixtureUsage:
        if data.get("read_schema") != _READ_SCHEMA:
            raise ValueError("Fixture record has no supported read evidence")
        if data["dep_hash"] != key:
            raise ValueError("Fixture record has a different dependency hash")
        if not isinstance(data["tests"], dict) or not isinstance(data["fixtures"], list):
            raise ValueError("Malformed fixture record inventories")
        usage = cls()
        for path, (digest, fixtures) in data["tests"].items():
            if not isinstance(fixtures, list):
                raise ValueError("Malformed test fixture closure")
            usage.tests[_path(path)] = _hash(digest), set(map(_fixture_id, fixtures))
        for fixture, digest, executed in data["fixtures"]:
            identity = _fixture_id(fixture)
            if identity in usage.fixtures:
                raise ValueError("Duplicate fixture identity")
            usage.fixtures[identity] = _hash(digest), _hashes(executed)
        for fixture, ran in data.get("fixture_functions", []):
            if any(not isinstance(name, str) or not name for _, name in ran):
                raise ValueError("Invalid function in fixture record")
            usage.fixture_functions[_fixture_id(fixture)] = {
                (_path(path), name) for path, name in ran}
        if not usage.fixture_functions.keys() <= usage.fixtures.keys():
            raise ValueError("Recorded functions have no fixture")
        if any(not used <= usage.fixtures.keys() for _, used in usage.tests.values()):
            raise ValueError("Test refers to a missing fixture identity")
        usage.conftests = _hashes(data["conftests"])
        if any(PurePosixPath(path).name != "conftest.py" for path in usage.conftests):
            raise ValueError("Invalid conftest inventory")
        usage.reads = {_path(path): RepoReads.decode(reads)
                       for path, reads in data["reads"].items()}
        usage.fixture_reads = {_fixture_id(identity): RepoReads.decode(reads)
                               for identity, reads in data["fixture_reads"]}
        usage.conftest_reads = {_path(path): RepoReads.decode(reads)
                                for path, reads in data["conftest_reads"].items()}
        if (
            usage.reads.keys() != usage.tests.keys()
            or not usage.fixture_reads.keys() <= usage.fixtures.keys()
            or not usage.conftest_reads.keys() <= usage.conftests.keys()
        ):
            raise ValueError("Recorded reads have an invalid owner inventory")
        if not isinstance(data["unattributed"], dict) or any(
            not isinstance(event, str) or type(count) is not int or count < 1
            for event, count in data["unattributed"].items()
        ):
            raise ValueError("Invalid unattributed read counts")
        usage.unattributed = data["unattributed"].copy()
        if not isinstance(data["deselected"], list):
            raise ValueError("Malformed deselected test inventory")
        usage.deselected = set(map(_path, data["deselected"]))
        if not usage.deselected <= usage.tests.keys():
            raise ValueError("Deselected file is missing from the test inventory")
        return usage

    @classmethod
    def read(cls, path: Path, key: str) -> FixtureUsage:
        try:
            return cls.decode(json.loads(path.read_bytes()), key)
        except (AttributeError, KeyError, TypeError) as exc:
            raise ValueError("Malformed fixture record") from exc

    def write(self, path: Path, key: str) -> None:
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            staged = Path(temp) / path.name
            staged.write_text(json.dumps(self.encode(key), separators=(",", ":")), encoding="utf-8")
            staged.replace(path)

    def merge(self, other: FixtureUsage, *, workers: bool = False) -> None:
        if self.conftests != other.conftests:
            raise ValueError("Fixture records have different conftest inventories")
        # A selected item on either side prevents the entire file counting as zero.
        self.deselected = (
            (self.deselected - other.tests.keys())
            | (other.deselected - self.tests.keys())
            | (self.deselected & other.deselected)
        )
        for path, (digest, used) in other.tests.items():
            if path in self.tests:
                previous_digest, previous_tests = self.tests[path]
                if not workers or previous_digest != digest:
                    raise ValueError(f"Overlapping test files in fixture records: {path}")
                previous_tests.update(used)
            else:
                self.tests[path] = digest, used.copy()
        for identity, (digest, executed) in other.fixtures.items():
            previous_digest, previous_files = self.fixtures.setdefault(identity, (digest, {}))
            if previous_digest != digest or any(
                path in previous_files and previous_files[path] != sha
                for path, sha in executed.items()
            ):
                raise ValueError(f"Inconsistent fixture dependencies: {identity}")
            previous_files.update(executed)
        for identity, ran in other.fixture_functions.items():
            self.fixture_functions.setdefault(identity, set()).update(ran)
        _merge_reads(self.reads, other.reads)
        _merge_reads(self.fixture_reads, other.fixture_reads)
        _merge_reads(self.conftest_reads, other.conftest_reads)
        for event, count in other.unattributed.items():
            self.unattributed[event] = self.unattributed.get(event, 0) + count


_Owner = TypeVar("_Owner", str, FixtureId)


def _merge_reads(ours: dict[_Owner, RepoReads], theirs: dict[_Owner, RepoReads]) -> None:
    for owner, reads in theirs.items():
        ours.setdefault(owner, RepoReads()).update(reads)


def fixture_artifact_name(repo: Path) -> str:
    return f"{_FIXTURE_PREFIX}-{dep_hash(repo)}"


def fetch_fixtures(
    repo: Path, *, within: str | None = None, earlier: bool = False,
) -> Path | None:
    """Read fixture evidence through the same complete-master admission as testmon.

    `earlier` takes the record made before the latest dependency change. It still answers which
    files each test opened, but not which code a test runs under the new packages.
    """
    try:
        name = _repo_name(repo)
        for key in _earlier_keys(repo) if earlier else (dep_hash(repo),):
            for artifact, _ in _record_artifacts(repo, name, f"{_FIXTURE_PREFIX}-{key}", within):
                data = artifact_file(repo, name, artifact, RECORD_NAME)
                usage = FixtureUsage.decode(json.loads(data), key)
                target = repo / RECORD_NAME
                usage.write(target, dep_hash(repo))
                return target
    except (AttributeError, OSError, RuntimeError, KeyError, TypeError, ValueError,
            zipfile.BadZipFile, subprocess.SubprocessError):
        return None
    return None


def _merge_shard(db: sqlite3.Connection, source: Path) -> None:
    db.execute("ATTACH DATABASE ? AS shard", (source.resolve().as_uri() + "?mode=ro",))
    try:
        with db:
            version = db.execute("PRAGMA main.user_version").fetchone()
            if db.execute("PRAGMA shard.user_version").fetchone() != version:
                raise ValueError("Shard uses a different testmon schema")
            query = "SELECT id, environment_name, system_packages, python_version FROM "
            environment = db.execute(query + "main.environment").fetchall()
            shard_environment = db.execute(query + "shard.environment").fetchall()
            if len(environment) != 1 or shard_environment != environment:
                raise ValueError("Shard uses a different testmon environment")
            if db.execute("""
                SELECT 1 FROM shard.test_execution incoming
                JOIN main.test_execution stored USING (environment_id, test_name)
                LIMIT 1
            """).fetchone():
                raise ValueError("Shard contains an already recorded test")
            db.execute("""
                INSERT OR IGNORE INTO main.file_fp (filename, method_checksums, mtime, fsha)
                SELECT DISTINCT filename, method_checksums, NULL, fsha FROM shard.file_fp
                WHERE fsha IS NOT NULL
            """)
            db.execute("""
                INSERT INTO main.file_fp (filename, method_checksums, mtime, fsha)
                SELECT DISTINCT filename, method_checksums, NULL, fsha FROM shard.file_fp incoming
                WHERE fsha IS NULL AND NOT EXISTS (
                    SELECT 1 FROM main.file_fp stored
                    WHERE stored.filename = incoming.filename AND stored.fsha IS NULL
                    AND stored.method_checksums = incoming.method_checksums
                )
            """)
            offset, = db.execute("SELECT coalesce(max(id), 0) FROM main.test_execution").fetchone()
            db.execute("""
                INSERT INTO main.test_execution
                SELECT id + ?, environment_id, test_name, duration, failed, forced
                FROM shard.test_execution
            """, (offset,))
            db.execute("""
                INSERT INTO main.test_execution_file_fp
                SELECT link.test_execution_id + ?, min(stored.id)
                FROM shard.test_execution_file_fp link
                JOIN shard.file_fp incoming ON incoming.id = link.fingerprint_id
                JOIN main.file_fp stored ON stored.filename = incoming.filename
                    AND stored.fsha IS incoming.fsha
                    AND stored.method_checksums = incoming.method_checksums
                GROUP BY link.test_execution_id, link.fingerprint_id
            """, (offset,))
    finally:
        db.execute("DETACH DATABASE shard")


def merge(repo: Path, records: list[Path]) -> Path:
    """Merge disjoint executions, remapping SQLite IDs and deduplicating fingerprints."""
    from testmon.db import DATA_VERSION

    with tempfile.TemporaryDirectory(dir=repo) as temporary:
        record = Path(temporary) / DB_NAME
        shutil.copyfile(records[0], record)
        with closing(sqlite3.connect(record, uri=True)) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] != DATA_VERSION:
                raise ValueError("Unsupported testmon schema")
            for source in records[1:]:
                _merge_shard(db, source)
            with db:
                db.execute("INSERT OR REPLACE INTO metadata VALUES (?, ?)",
                           (_HASH_KEY, dep_hash(repo)))
        target = repo / DB_NAME
        record.replace(target)
        return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("hash", "name", "fetch", "fetch-fixtures"))
    parser.add_argument("--repo", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    if args.command == "hash":
        print(dep_hash(args.repo))
        return 0
    if args.command == "name":
        print(artifact_name(args.repo))
        return 0
    record = fetch_fixtures(args.repo) if args.command == "fetch-fixtures" else fetch(args.repo)
    if record is None:
        print("testmon_record: no matching dependency record", file=sys.stderr)
        return 1
    print(f"testmon_record: {record}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
