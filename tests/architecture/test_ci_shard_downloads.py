"""Shard report downloads, in both layouts download-artifact produces."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from scripts import ci_ledger, ci_plan
from tests.architecture.test_ci_backend_acceptance import stage_complete_run
from tests.architecture.test_ci_plan_ledger import (
    NAME,
    NODE,
    REPO,
    SIGNATURE,
    TODAY,
    _master_run,
    _xml,
)


def test_a_complete_run_reads_every_shard(tmp_path):
    from scripts.ci_shards import SHARDS

    reports = tmp_path / "backend-reports"
    for index in range(SHARDS):
        shard = reports / f"backend-acceptance-shard-{index}-1"
        shard.mkdir(parents=True)
        (shard / "phase-0.xml").write_bytes(_xml({f"{NAME}[{index}]": "passed"}))
        (shard / "pytest-exit").write_text("0")
    attempts = ci_ledger.downloaded_attempts(reports, 1, sharded=True)
    assert len(attempts) == 1 and len(attempts[0].passed) == SHARDS
    with pytest.raises(ValueError, match="missing shard report evidence"):
        ci_ledger.downloaded_attempts(reports, 1, sharded=True, count=SHARDS + 1)


def test_a_lone_shard_unpacked_without_its_folder_is_read(tmp_path):
    reports = tmp_path / "backend-reports"
    reports.mkdir()
    (reports / "phase-0.xml").write_bytes(_xml({NAME: "passed"}))
    (reports / "pytest-exit").write_text("0")
    attempts = ci_ledger.downloaded_attempts(reports, 2, sharded=True, count=1)
    assert len(attempts) == 1 and len(attempts[0].passed) == 1
    with pytest.raises(ValueError, match="missing shard report evidence"):
        ci_ledger.downloaded_attempts(reports, 2, sharded=True, count=2)


OTHER = NODE + "[other]"


def _save(reports, shard, attempt, first, retry=None):
    """One shard's report, with the outcomes of its failed tests when it ran them again."""
    bundle = reports / f"backend-acceptance-shard-{shard}-{attempt}"
    bundle.mkdir(parents=True)
    for prefix, name, outcomes in (("", "pytest", first), ("retry-", "retry", retry)):
        if outcomes is not None:
            (bundle / f"{prefix}phase-0.xml").write_bytes(_xml(outcomes))
            (bundle / f"{name}-exit").write_text(str(int("failure" in outcomes.values())))
    return bundle


def _verdict(reports, attempt=1, count=1):
    attempts = ci_ledger.downloaded_attempts(reports, attempt, sharded=True, count=count)
    return ci_ledger.compare_attempts(attempts, {}, lambda _: True)


def test_a_failure_that_passes_its_retry_is_noise_and_keeps_every_other_pass(tmp_path):
    _save(tmp_path, 0, 1, {NAME: "failure", NAME + "[steady]": "passed"}, {NAME: "passed"})
    _save(tmp_path, 1, 1, {NAME + "[other]": "passed"})
    attempts = ci_ledger.downloaded_attempts(tmp_path, 1, sharded=True, count=2)
    assert attempts[0].failed == {NODE: {SIGNATURE}}
    summary = ci_ledger.summarize(TODAY, attempts, {})
    assert (summary.noise, summary.passed) == ({NODE}, {NODE + "[steady]", OTHER})
    assert not _verdict(tmp_path, count=2).red


@pytest.mark.parametrize("retry", [None, "failure", "skipped"])
def test_a_failure_that_no_retry_passes_is_red(tmp_path, retry):
    _save(tmp_path, 0, 1, {NAME: "failure", NAME + "[other]": "failure"},
          retry and {NAME: retry, NAME + "[other]": "passed"})
    verdict = _verdict(tmp_path)
    assert (verdict.red, verdict.noise) == (({NODE}, {OTHER}) if retry else ({NODE, OTHER}, set()))


@pytest.mark.parametrize(("retry", "again", "again_retry", "red"), [
    ("passed", None, None, set()),  # the next attempt runs only the shard that had no retry
    ("passed", "passed", None, set()),
    ("passed", "failure", "passed", set()),  # passes its retry in both attempts
    ("failure", "passed", None, set()),  # a clean next attempt clears a failed retry
    ("failure", "failure", "failure", {NODE}),  # failed across both attempts
])
def test_a_later_attempt_starts_from_what_each_retry_decided(
    tmp_path, retry, again, again_retry, red,
):
    _save(tmp_path, 0, 1, {NAME: "failure"}, {NAME: retry})
    _save(tmp_path, 1, 1, {NAME + "[other]": "failure"})
    if again:
        _save(tmp_path, 0, 2, {NAME: again}, {NAME: again_retry} if again_retry else None)
    _save(tmp_path, 1, 2, {NAME + "[other]": "passed"})
    assert _verdict(tmp_path, 2, 2).red == red


@pytest.mark.parametrize(("name", "data"), [
    ("retry-exit", None),
    ("retry-exit", b"1"),
    ("retry-phase-0.xml", None),
    ("retry-phase-0.xml", b"<testsuite"),
    ("retry-phase-0.xml", _xml({})),
    ("retry-phase-0.xml", _xml({NAME: "failure"})),
    ("retry-phase-0.xml", _xml({NAME + "[never failed]": "passed"})),
])
def test_a_damaged_retry_leaves_no_verdict(tmp_path, name, data):
    bundle = _save(tmp_path, 0, 1, {NAME: "failure"}, {NAME: "passed"})
    assert not _verdict(tmp_path).red
    (bundle / name).unlink()
    if data is not None:
        (bundle / name).write_bytes(data)
    with pytest.raises(ci_ledger.EVIDENCE_ERRORS):
        _verdict(tmp_path)


def test_a_hosted_artifact_gives_the_same_attempts_as_its_download(tmp_path):
    from scripts.ci_shards import SHARDS

    _save(tmp_path, 0, 1, {NAME: "failure"}, {NAME: "passed"})
    bundles = [tmp_path / "backend-acceptance-shard-0-1", *(
        _save(tmp_path, index, 1, {f"{NAME}[{index}]": "passed"}) for index in range(1, SHARDS)
    )]

    def gh(repo, command, endpoint, *flags, binary=False):
        if endpoint.endswith("/artifacts?per_page=100"):
            return json.dumps([{"artifacts": [
                {"id": key, "name": bundle.name, "expired": False}
                for key, bundle in enumerate(bundles, 1)
            ]}])
        assert binary and endpoint.endswith("/zip")
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as zipped:
            for file in bundles[int(endpoint.split("/")[-2]) - 1].iterdir():
                zipped.write(file, file.name)
        return archive.getvalue()

    run = _master_run(path=ci_ledger.COMPLETE_WORKFLOW, event="push")
    attempts = ci_ledger.GitHubReports(tmp_path, REPO, gh).attempts(run)
    assert attempts == ci_ledger.downloaded_attempts(tmp_path, 1, sharded=True)
    assert [NODE in report.passed for report in attempts] == [False, True]


def test_a_complete_run_is_green_when_its_failed_test_passes_the_retry(
    tmp_path, monkeypatch, capsys,
):
    stage_complete_run(tmp_path, monkeypatch, lambda i: _xml({f"{NAME}[{i}]": "passed"}))
    monkeypatch.setattr(ci_plan, "_escape_report", lambda *_: [])
    shard = tmp_path / "backend-reports/backend-acceptance-shard-0-1"
    (shard / "phase-0.xml").write_bytes(_xml({NAME: "failure"}))
    (shard / "pytest-exit").write_text("1")
    assert ci_plan.main() == 1
    assert not (tmp_path / ci_ledger.NOISE_FILE).exists()
    (shard / "retry-phase-0.xml").write_bytes(_xml({NAME: "passed"}))
    (shard / "retry-exit").write_text("0")
    assert ci_plan.main() == 0
    assert f"- noise: {NODE!r}" in capsys.readouterr().out
    assert json.loads((tmp_path / ci_ledger.NOISE_FILE).read_text()) == {"noise": [NODE]}


def _history_runs() -> dict[int, dict]:
    return {
        run_id: _master_run(
            id=run_id, path=ci_ledger.COMPLETE_WORKFLOW, event="push", conclusion="success",
            created_at=f"2026-01-{run_id - 85:02}T00:00:00Z", head_sha=f"{run_id:040x}",
            run_attempt=1,
        )
        for run_id in range(94, 101)
    }


def test_candidate_history_reads_older_first_attempt_retry_noise_from_summary_artifacts(tmp_path):
    from scripts.ci_shards import SHARDS

    runs, noisy = _history_runs(), {94, 95}
    zips_requested, jobs_requested = [], []

    def gh(repo, command, endpoint, *flags, binary=False):
        assert repo == tmp_path and command == "api"
        path, _, query = endpoint.removeprefix(f"repos/{REPO}/actions/").partition("?")
        if path.startswith("workflows/"):
            listed = list(runs.values()) if path == "workflows/complete.yml/runs" else []
            return json.dumps([{"workflow_runs": listed}])
        if path == "runs/100":
            return json.dumps(runs[100])
        if path == "artifacts" and query.startswith(f"name={ci_ledger.NOISE_ARTIFACT}-1&"):
            assert "--slurp" in flags
            return json.dumps([{"artifacts": [
                {"id": 500 + rid, "name": f"{ci_ledger.NOISE_ARTIFACT}-1", "expired": False,
                 "workflow_run": {"id": rid}}
                for rid in sorted(noisy)
            ]}])
        resource, raw_id, action = path.split("/")
        item_id = int(raw_id)
        if resource == "runs" and action == "jobs":
            jobs_requested.append(item_id)
            return json.dumps({"jobs": [{"name": "complete-plan", "conclusion": "success"}]})
        if resource == "runs" and action == "artifacts":
            assert item_id in (99, 98), "older attempt-1 runs must not list shard artifacts"
            return json.dumps([{"artifacts": [
                {"id": item_id * 100 + i, "name": f"backend-acceptance-shard-{i}-1",
                 "expired": False}
                for i in range(SHARDS)
            ]}])
        assert resource == "artifacts" and action == "zip" and binary
        zips_requested.append(item_id)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            if 500 <= item_id < 600:
                bundle.writestr(ci_ledger.NOISE_FILE, json.dumps({"noise": [NODE]}))
            else:
                bundle.writestr("phase-0.xml", _xml({f"{NAME}[{item_id}]": "passed"}))
                bundle.writestr("pytest-exit", "0")
        return archive.getvalue()

    reports = ci_ledger.GitHubReports(tmp_path, REPO, gh)
    history = reports.candidate_history(
        TODAY, 100, [ci_ledger.Results(passed={NODE})], {}, lambda _: {},
    )
    assert ci_ledger.candidates(history, {}, TODAY) == ([NODE], [])
    assert jobs_requested == [99, 98, 95, 94]
    assert [aid for aid in zips_requested if aid < 1000] == [595, 594]


def test_unreadable_noise_index_leaves_candidate_history_unavailable(tmp_path):
    from scripts.ci_shards import SHARDS

    runs = _history_runs()

    def gh(repo, command, endpoint, *flags, binary=False):
        path, _, query = endpoint.removeprefix(f"repos/{REPO}/actions/").partition("?")
        if path.startswith("workflows/"):
            listed = list(runs.values()) if path == "workflows/complete.yml/runs" else []
            return json.dumps([{"workflow_runs": listed}])
        if path == "runs/100":
            return json.dumps(runs[100])
        if path == "artifacts" and query.startswith(f"name={ci_ledger.NOISE_ARTIFACT}-1&"):
            raise RuntimeError("GitHub API 502")
        resource, raw_id, action = path.split("/")
        item_id = int(raw_id)
        if resource == "runs" and action == "jobs":
            return json.dumps({"jobs": [{"name": "complete-plan", "conclusion": "success"}]})
        if resource == "runs" and action == "artifacts":
            return json.dumps([{"artifacts": [
                {"id": item_id * 100 + i, "name": f"backend-acceptance-shard-{i}-1",
                 "expired": False}
                for i in range(SHARDS)
            ]}])
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("phase-0.xml", _xml({f"{NAME}[{item_id}]": "passed"}))
            bundle.writestr("pytest-exit", "0")
        return archive.getvalue()

    reports = ci_ledger.GitHubReports(tmp_path, REPO, gh)
    with pytest.raises(RuntimeError, match="GitHub API 502"):
        reports.candidate_history(TODAY, 100, [ci_ledger.Results(passed={NODE})], {}, lambda _: {})


@pytest.mark.parametrize("payload", [
    b"{}", b'{"noise": "not-a-list"}', b'{"noise": ["invalid-node"]}', b'{"noise": [], "x": 1}',
])
def test_parse_noise_rejects_malformed_payloads(payload):
    with pytest.raises(ValueError):
        ci_ledger.parse_noise(payload)
