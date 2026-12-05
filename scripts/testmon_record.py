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
import zipfile
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
DB_NAME = ".testmondata"
_ARTIFACT_PREFIX = "testmon-data"
_HASH_KEY = "nora:dep_hash"
_HEAD_KEY = "nora:head_sha"


def _minor(version: str) -> str:
    return ".".join(version.split(".")[:2])


def dep_hash(repo: Path) -> str:
    """Fingerprint of the lock, project and interpreter minor version."""
    digest = hashlib.sha256()
    for name in ("uv.lock", "pyproject.toml"):
        digest.update(hashlib.sha256((repo / name).read_bytes()).digest())
    digest.update(_minor(platform.python_version()).encode())
    return digest.hexdigest()[:16]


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


def master_artifacts(repo: Path, name: str, artifact_name: str) -> Iterator[tuple[dict, dict]]:
    """Find exact-name artifacts from completed master acceptance runs."""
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


def _record_artifacts(repo: Path, name: str, artifact_name: str) -> Iterator[tuple[dict, dict]]:
    for artifact, run in master_artifacts(repo, name, artifact_name):
        run_id = artifact["workflow_run"]["id"]
        jobs = json.loads(_gh(
            repo, "api", f"repos/{name}/actions/runs/{run_id}/jobs?per_page=100",
        ))
        if any(
            job["name"] == "complete-record" and job["conclusion"] == "success"
            for job in jobs["jobs"]
        ):
            yield artifact, run


def fetch(repo: Path) -> Path | None:
    """Fetch and adapt the newest matching complete master record."""
    try:
        name, key = _repo_name(repo), dep_hash(repo)
        for artifact, run in _record_artifacts(repo, name, f"{_ARTIFACT_PREFIX}-{key}"):
            data = artifact_file(repo, name, artifact, DB_NAME)
            installed = _install(repo, data, key, run["head_sha"])
            if installed is not None:
                return installed
        return None
    except (OSError, RuntimeError, KeyError, ValueError, sqlite3.Error, zipfile.BadZipFile,
            subprocess.SubprocessError):
        return None


def fixture_artifact_name(repo: Path) -> str:
    return f"fixture-usage-{dep_hash(repo)}"


def fetch_fixtures(repo: Path) -> Path | None:
    """Read fixture evidence through the same complete-master admission as testmon."""
    from scripts.fixture_record import RECORD_NAME, FixtureUsage

    try:
        name, key = _repo_name(repo), dep_hash(repo)
        for artifact, _ in _record_artifacts(repo, name, fixture_artifact_name(repo)):
            data = artifact_file(repo, name, artifact, RECORD_NAME)
            usage = FixtureUsage.decode(json.loads(data), key)
            target = repo / RECORD_NAME
            usage.write(target, key)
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
