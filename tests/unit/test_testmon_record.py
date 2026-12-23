"""Master complete-run provenance for downloadable testmon records."""

from __future__ import annotations

import io
import json
import sqlite3
import subprocess
import zipfile
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from testmon.db import DB
from testmon.process_code import checksums_to_blob

from scripts import ci_ledger, ci_shards, testmon_record
from scripts.fixture_record import RECORD_NAME, FixtureUsage, merge_records
from scripts.testmon_record import DB_NAME, RepoReads, RepoWideCause, fetch

REPO = "mikeng-io/nora"
GOOD_SHA = "0" * 40


def _zip(root: Path) -> bytes:
    path = root / "producer.sqlite"
    with DB(str(path)) as db:
        db.fetch_or_create_environment("default", "", "3.12.9")
        with db.con:
            db.con.execute(
                "INSERT INTO metadata VALUES (?, ?)",
                ("nora:dep_hash", testmon_record.dep_hash(root)),
            )
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as bundle:
        bundle.write(path, DB_NAME)
    return blob.getvalue()


def _artifact(name: str, run_id: int, *, expired: bool = False,
              created: str = "2026-12-04") -> dict:
    return {
        "id": 1000 + run_id, "name": name, "expired": expired, "created_at": created,
        "workflow_run": {"id": run_id, "head_branch": "master", "head_sha": GOOD_SHA},
    }


def _run(**overrides) -> dict:
    return {
        "path": ".github/workflows/ci.yml", "event": "push", "head_branch": "master",
        "status": "completed", "conclusion": "success",
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO}, "head_sha": GOOD_SHA,
        **overrides,
    }


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text("[project]\nversion = '1'\n")
    (tmp_path / "uv.lock").write_text("x\n")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    return tmp_path


def _serve(monkeypatch, repo, artifacts, runs, *, join="success", plans=None):
    """The query is filtered before pagination, as in GitHub's artifact API."""
    archive = _zip(repo)
    reads = []

    def gh(repo: Path, command: str, endpoint: str, *flags: str, binary: bool = False):
        assert command == "api"
        url = urlsplit(endpoint)
        if url.path.endswith("/actions/artifacts"):
            name = parse_qs(url.query).get("name", [None])[0]
            matches = [a for a in artifacts if name is None or a["name"] == name]
            if name is None:
                matches = matches[:300]  # Unfiltered listing exceeds the available window.
            pages = [{"artifacts": matches[offset:offset + 100], "total_count": len(matches)}
                     for offset in range(0, len(matches), 100)] or [{"artifacts": []}]
            return json.dumps(pages if "--slurp" in flags else pages[0])
        if url.path.endswith("/zip"):
            assert binary
            reads.append(int(url.path.split("/")[-2]) - 1000)
            return archive
        if url.path.endswith("/jobs"):
            run_id = int(url.path.split("/")[-2])
            plan = (plans or {}).get(run_id, "success")
            return json.dumps({"jobs": [
                {"name": "complete-plan", "conclusion": plan},
                {"name": "complete-record", "conclusion": join},
            ]})
        run_id = int(url.path.split("/")[-1])
        return json.dumps({"id": run_id, **runs[run_id]})

    monkeypatch.setattr(testmon_record, "_gh", gh)
    return reads


def test_exact_name_finds_week_old_record_behind_three_thousand_artifacts(repo, monkeypatch):
    other = [_artifact(f"unrelated-{index}", index + 2) for index in range(3000)]
    record = _artifact(testmon_record.artifact_name(repo), 1, created="2026-11-28")
    reads = _serve(monkeypatch, repo, [*other, record], {1: _run()})
    assert fetch(repo) == repo / DB_NAME
    assert reads == [1]
    with closing(sqlite3.connect(repo / DB_NAME)) as db:
        assert db.execute(
            "SELECT data FROM metadata WHERE dataid = 'nora:head_sha'"
        ).fetchone() == (GOOD_SHA,)


@pytest.mark.parametrize("bad_run", [
    _run(event="pull_request"),
    _run(path=".github/workflows/admin.yml"),
    _run(head_repository={"full_name": "fork-owner/nora"}),
    _run(head_sha="f" * 40),
    _run(head_branch="release/x"),
    _run(status="in_progress", conclusion=None),
    _run(conclusion="cancelled"),
])
def test_a_wrong_run_is_not_accepted(repo, monkeypatch, bad_run):
    artifact = _artifact(testmon_record.artifact_name(repo), 1)
    reads = _serve(monkeypatch, repo, [artifact], {1: bad_run})
    assert fetch(repo) is None
    assert reads == []


@pytest.mark.parametrize("workflow", ci_ledger.WORKFLOWS)
def test_a_red_master_run_with_a_successful_record_is_accepted(repo, monkeypatch, workflow):
    artifact = _artifact(testmon_record.artifact_name(repo), 1)
    reads = _serve(monkeypatch, repo, [artifact], {1: _run(conclusion="failure", path=workflow)})
    assert fetch(repo) == repo / DB_NAME
    assert reads == [1]


@pytest.mark.parametrize(("expired", "join"), [(True, "success"), (False, "failure")])
def test_unavailable_complete_record_is_not_accepted(repo, monkeypatch, expired, join):
    artifact = _artifact(testmon_record.artifact_name(repo), 1, expired=expired)
    reads = _serve(monkeypatch, repo, [artifact], {1: _run()}, join=join)
    assert fetch(repo) is None
    assert reads == []


def test_newest_valid_record_wins_when_a_newer_producer_is_rejected(repo, monkeypatch):
    name = testmon_record.artifact_name(repo)
    artifacts = [
        _artifact(name, 1, created="2026-12-01"),
        _artifact(name, 2, created="2026-12-02"),
        _artifact(name, 3, created="2026-12-03"),
    ]
    runs = {1: _run(), 2: _run(), 3: _run(event="pull_request")}
    reads = _serve(monkeypatch, repo, artifacts, runs)
    assert fetch(repo) == repo / DB_NAME
    assert reads == [2]


def test_merged_edges_keep_their_fingerprint_when_shard_ids_collide(repo):
    records = []
    filename, file_sha = "pkg/helper.py", "a" * 40
    first, second = checksums_to_blob([11]), checksums_to_blob([22])
    for node, checksum in (("test_one", first), ("test_two", second)):
        record = repo / f"{node}.sqlite"
        with DB(str(record)) as db, db.con:
            environment, _ = db.fetch_or_create_environment("default", "", "3.12.9")
            execution = db.con.execute(
                "INSERT INTO test_execution (environment_id, test_name) VALUES (?, ?)",
                (environment, node),
            ).lastrowid
            fingerprint = db.fetch_or_create_file_fp(filename, file_sha, checksum)
            db.con.execute(
                "INSERT INTO test_execution_file_fp VALUES (?, ?)", (execution, fingerprint),
            )
        records.append(record)

    with closing(sqlite3.connect(testmon_record.merge(repo, records))) as db:
        edges = set(db.execute("""
            SELECT test_name, filename, fsha, method_checksums
            FROM test_execution_file_fp AS edge
            JOIN test_execution AS test ON test.id = edge.test_execution_id
            JOIN file_fp AS fp ON fp.id = edge.fingerprint_id
        """))

    assert edges == {
        ("test_one", filename, file_sha, bytes(first)),
        ("test_two", filename, file_sha, bytes(second)),
    }


def test_only_complete_runs_supply_named_duration_artifacts(repo, monkeypatch):
    name = "complete-durations"
    artifacts = [
        _artifact(name, 1, created="2026-12-01"),
        _artifact(name, 2, created="2026-12-02"),
        _artifact(name, 3, created="2026-12-03"),
    ]
    runs = {1: _run(), 2: _run(path=ci_ledger.COMPLETE_WORKFLOW), 3: _run()}
    _serve(monkeypatch, repo, artifacts, runs, plans={3: "skipped"})
    serve = testmon_record._gh

    def gh(repo, command, endpoint, *flags, binary=False):
        if endpoint.endswith("/zip"):
            assert binary and endpoint.endswith("/artifacts/1002/zip")
            archive = io.BytesIO()
            with zipfile.ZipFile(archive, "w") as zipped:
                zipped.writestr(ci_shards.DURATIONS, '{"tests/unit/test_example.py": 1}')
            return archive.getvalue()
        return serve(repo, command, endpoint, *flags, binary=binary)

    monkeypatch.setattr(testmon_record, "_gh", gh)
    ci_shards.latest_durations(repo)
    assert json.loads((repo / ci_shards.DURATIONS).read_text()) == {"tests/unit/test_example.py": 1}


@pytest.mark.parametrize("bad_record", [None, "head", "key", "job", "old-schema"])
def test_fixture_usage_uses_complete_master_artifact_admission(repo, monkeypatch, bad_record):
    key = testmon_record.dep_hash(repo)
    name = testmon_record.fixture_artifact_name(repo)
    run = _run(path=ci_ledger.COMPLETE_WORKFLOW,
               head_branch="evidence" if bad_record == "head" else "master")
    _serve(monkeypatch, repo, [_artifact(name, 1)], {1: run},
           join="failure" if bad_record == "job" else "success")
    serve = testmon_record._gh
    usage = FixtureUsage()
    usage.tests = {"tests/test_example.py": ("a" * 64, set())}
    reads = []

    def gh(repo, command, endpoint, *flags, binary=False):
        if endpoint.endswith("/zip"):
            assert binary and endpoint.endswith("/artifacts/1001/zip")
            reads.append(endpoint)
            archive = io.BytesIO()
            with zipfile.ZipFile(archive, "w") as zipped:
                record_key = "different" if bad_record == "key" else key
                payload = usage.encode(record_key)
                if bad_record == "old-schema":
                    payload["read_schema"] = 4
                zipped.writestr(RECORD_NAME, json.dumps(payload))
            return archive.getvalue()
        return serve(repo, command, endpoint, *flags, binary=binary)

    monkeypatch.setattr(testmon_record, "_gh", gh)
    installed = testmon_record.fetch_fixtures(repo)
    if bad_record is None:
        assert installed == repo / RECORD_NAME
        assert FixtureUsage.read(installed, key).tests == usage.tests
    else:
        assert installed is None and not (repo / RECORD_NAME).exists()
    assert bool(reads) == (bad_record in (None, "key", "old-schema"))


def _commit(repo: Path, **files: str) -> str:
    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 - fixed git argv, temporary repository
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=repo, capture_output=True, text=True, check=True,
        ).stdout.strip()

    if not (repo / ".git").exists():
        git("init", "-q")
    for name, text in files.items():
        (repo / name.replace("_", ".")).write_text(text)
    git("add", "pyproject.toml", "uv.lock")
    git("commit", "-q", "--no-verify", "--allow-empty", "-m", "test: fixture")
    return git("rev-parse", "HEAD")


def _serve_fixtures(monkeypatch, repo, records):
    """One master run for each (dependency key, head, test file), oldest first."""
    artifacts, runs, payloads = [], {}, {}
    for run_id, (key, head, test) in enumerate(records, 1):
        artifact = _artifact(f"fixture-usage-{key}", run_id, created=f"2026-12-0{run_id}")
        artifact["workflow_run"]["head_sha"] = head
        artifacts.append(artifact)
        runs[run_id] = _run(path=ci_ledger.COMPLETE_WORKFLOW, head_sha=head)
        usage = FixtureUsage()
        usage.tests = {test: ("a" * 64, set())}
        payloads[1000 + run_id] = usage.encode(key)
    _serve(monkeypatch, repo, artifacts, runs)
    serve = testmon_record._gh

    def gh(repo, command, endpoint, *flags, binary=False):
        if not endpoint.endswith("/zip"):
            return serve(repo, command, endpoint, *flags, binary=binary)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr(RECORD_NAME, json.dumps(payloads[int(endpoint.split("/")[-2])]))
        return archive.getvalue()

    monkeypatch.setattr(testmon_record, "_gh", gh)


def test_the_record_before_the_last_dependency_change_answers_until_a_new_one_exists(
    repo, monkeypatch,
):
    older = _commit(repo, pyproject_toml=_PYPROJECT, uv_lock=_LOCK)
    old_key = testmon_record.dep_hash(repo)
    recorded = _commit(repo, uv_lock=_LOCK + _EXTRA_PACKAGE)
    last_key = testmon_record.dep_hash(repo)
    _commit(repo, pyproject_toml=_PYPROJECT.replace('"-q"', '"-q -x"'))
    _commit(repo, pyproject_toml=(repo / "pyproject.toml").read_text().replace("1.0.0", "1.0.1"))
    key = testmon_record.dep_hash(repo)
    assert len({old_key, last_key, key}) == 3
    _serve_fixtures(monkeypatch, repo, [
        (last_key, recorded, "tests/test_last.py"), (old_key, older, "tests/test_older.py"),
    ])

    assert testmon_record.fetch_fixtures(repo) is None
    installed = testmon_record.fetch_fixtures(repo, earlier=True)
    assert installed == repo / RECORD_NAME
    assert FixtureUsage.read(installed, key).tests.keys() == {"tests/test_last.py"}


def test_a_record_of_a_commit_outside_the_given_history_is_not_used(repo, monkeypatch):
    before = _commit(repo, pyproject_toml=_PYPROJECT, uv_lock=_LOCK)
    after = _commit(repo)
    key = testmon_record.dep_hash(repo)
    _serve_fixtures(monkeypatch, repo, [
        (key, before, "tests/test_before.py"), (key, after, "tests/test_after.py"),
    ])
    for within, test in ((None, "tests/test_after.py"), (before, "tests/test_before.py")):
        installed = testmon_record.fetch_fixtures(repo, within=within)
        assert installed is not None
        assert FixtureUsage.read(installed, key).tests.keys() == {test}


def test_read_rejects_repo_wide_test_without_a_cause(tmp_path):
    usage = FixtureUsage()
    usage.tests["test_reads.py"] = "a" * 64, set()
    usage.reads["test_reads.py"] = RepoReads(repo_wide=True)
    record = tmp_path / RECORD_NAME
    usage.write(record, "key")
    with pytest.raises(ValueError, match="Repo-wide mark and causes disagree"):
        FixtureUsage.read(record, "key")


def test_read_rejects_cause_without_a_repo_wide_mark(tmp_path):
    usage = FixtureUsage()
    usage.tests["test_reads.py"] = "a" * 64, set()
    usage.reads["test_reads.py"] = RepoReads(causes={RepoWideCause("open", file="test_reads.py")})
    record = tmp_path / RECORD_NAME
    usage.write(record, "key")
    with pytest.raises(ValueError, match="Repo-wide mark and causes disagree"):
        FixtureUsage.read(record, "key")


def test_shard_merge_folds_the_causes_of_shared_fixtures_and_conftests(tmp_path):
    conftest = "conftest.py"
    fixture = conftest, "resource", "resource"
    first, second, target = (tmp_path / name for name in ("first", "second", "merged"))
    walk = RepoWideCause("os.fwalk", file=conftest)
    process = RepoWideCause("subprocess.Popen", "git", file=conftest)
    imported = RepoWideCause("os.listdir", file=conftest)
    own = RepoWideCause("open", file="test_second.py")
    for path, name in ((first, "test_first.py"), (second, "test_second.py")):
        usage = FixtureUsage()
        usage.conftests[conftest] = "a" * 64
        usage.fixtures[fixture] = "a" * 64, {}
        usage.tests[name] = "b" * 64, {fixture}
        if path == first:
            usage.fixture_reads[fixture] = RepoReads(repo_wide=True, causes={walk})
        else:
            usage.fixture_reads[fixture] = RepoReads(repo_wide=True, causes={process})
            usage.conftest_reads[conftest] = RepoReads(repo_wide=True, causes={imported})
            usage.reads[name] = RepoReads(repo_wide=True, causes={own})
        usage.write(path, "key")

    merge_records((first, second), target, "key")
    result = FixtureUsage.read(target, "key")
    assert result.fixture_reads[fixture].causes == {walk, process}
    assert result.reads["test_first.py"].causes == {walk, process, imported}
    assert result.reads["test_second.py"].causes == {walk, process, imported, own}


_PYPROJECT = (
    '[project]\nname = "nora"\nversion = "1.0.0"\ndependencies = ["dep>=1"]\n\n'
    '[tool.pytest.ini_options]\naddopts = "-q"\n'
)
_LOCK = (
    'version = 1\n\n[[package]]\nname = "dep"\nversion = "1.0.0"\n\n'
    '[[package]]\nname = "nora"\nversion = "1.0.0"\ndependencies = [{ name = "dep" }]\n'
)
_EXTRA_PACKAGE = '\n[[package]]\nname = "extra"\nversion = "2.0.0"\n'


def _key(root: Path, pyproject: str = _PYPROJECT, lock: str = _LOCK) -> str:
    root.mkdir()
    (root / "pyproject.toml").write_text(pyproject)
    (root / "uv.lock").write_text(lock)
    return testmon_record.dep_hash(root)


def test_a_release_bump_keeps_the_dependency_key(tmp_path):
    bumped = _key(
        tmp_path / "release",
        _PYPROJECT.replace('version = "1.0.0"', 'version = "1.0.1"'),
        _LOCK.replace('name = "nora"\nversion = "1.0.0"', 'name = "nora"\nversion = "1.0.1"'),
    )
    assert bumped == _key(tmp_path / "recorded")


@pytest.mark.parametrize(("pyproject", "lock"), [
    pytest.param(_PYPROJECT, _LOCK.replace('name = "dep"\nversion = "1.0.0"',
                                           'name = "dep"\nversion = "1.0.1"'),
                 id="locked-dependency-version"),
    pytest.param(_PYPROJECT.replace('["dep>=1"]', '["dep>=1", "extra>=2"]'),
                 _LOCK + _EXTRA_PACKAGE, id="added-dependency"),
    pytest.param(_PYPROJECT.replace('"-q"', '"-q -x"'), _LOCK, id="pytest-option"),
])
def test_any_other_input_change_moves_the_dependency_key(tmp_path, pyproject, lock):
    assert _key(tmp_path / "changed", pyproject, lock) != _key(tmp_path / "recorded")


def test_another_python_minor_moves_the_dependency_key(tmp_path, monkeypatch):
    recorded = _key(tmp_path / "recorded")
    monkeypatch.setattr(testmon_record.platform, "python_version", lambda: "3.99.0")
    assert testmon_record.dep_hash(tmp_path / "recorded") != recorded


def test_an_unparseable_input_is_keyed_by_its_bytes(tmp_path):
    broken = _LOCK + "[[package\n"
    assert _key(tmp_path / "same", lock=broken) == _key(tmp_path / "copy", lock=broken)
    assert _key(tmp_path / "other", lock=broken + "x") != _key(tmp_path / "copy2", lock=broken)
    bumped = broken.replace('name = "nora"\nversion = "1.0.0"', 'name = "nora"\nversion = "1.0.1"')
    assert _key(tmp_path / "bumped", lock=bumped) != _key(tmp_path / "copy3", lock=broken)
