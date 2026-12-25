"""A merge leaves its full run to a newer one only while another full run is at work."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime

import pytest

from scripts import ci_plan, ci_turn
from tests.architecture.test_ci_plan_ledger import REPO, _master_run

OWN = 1


@pytest.fixture
def master(tmp_path, monkeypatch):
    """A checkout of master with four pushes: code, code, docs, code."""
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"

    def git(*args):
        return subprocess.run(  # noqa: S603 - fixed argv in a generated repository
            ["git", "-c", "user.name=t", "-c", "user.email=t", *args],
            cwd=repo if repo.exists() else tmp_path, check=True, capture_output=True, text=True,
        ).stdout.strip()

    git("init", "-q", "--bare", "-b", "master", str(origin))
    git("clone", "-q", str(origin), str(repo))
    git("checkout", "-q", "-b", "master")
    shas = []
    for number, path in enumerate(["nora/a.py", "nora/a.py", "docs/note.md", "nora/a.py"]):
        file = repo / path
        file.parent.mkdir(exist_ok=True)
        file.write_text(f"VALUE = {number}\n")
        git("add", ".")
        git("commit", "-q", "-m", path)
        shas.append(git("rev-parse", "HEAD"))
    git("push", "-q", "origin", "master")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    return repo, shas


def _github(monkeypatch, runs):
    """Runs by commit: (status, conclusion, whether its tests began). Returns the calls made."""
    listed = [_master_run(
        id=number, path=ci_plan.ci_ledger.COMPLETE_WORKFLOW, event="push", head_sha=sha,
        status=status, conclusion=conclusion, created_at=datetime.now(UTC).isoformat(),
    ) for number, (sha, (status, conclusion, _)) in enumerate(runs.items(), start=2)]
    began = [began for _, _, began in runs.values()]
    calls = []

    def gh(_repo, *args):
        calls.append(args)
        if args[0] == "run":
            return ""
        endpoint = args[1].partition("/actions/")[2]
        if endpoint.startswith("runs/"):
            number = int(endpoint.split("/")[1]) - 2
            tests = began[number]
            left = not tests and listed[number]["conclusion"] == "cancelled"
            return json.dumps({"jobs": [
                {"name": "classify", "conclusion": "cancelled" if left else "success",
                 "status": "completed"},
                {"name": "complete-plan", "status": "completed",
                 "conclusion": "success" if tests else "skipped"},
            ]})
        found = listed if "complete.yml" in endpoint else []
        if "head_sha=" in endpoint:
            found = [run for run in found if f"head_sha={run['head_sha']}" in endpoint]
        return json.dumps({"workflow_runs": found})

    monkeypatch.setattr(ci_plan.testmon_record, "_gh", gh)
    return calls


BUSY = ("in_progress", None, True)
WAITING = ("queued", None, False)
DONE = ("completed", "success", True)


@pytest.mark.parametrize("push", [0, 1, 3])
def test_of_merges_within_a_minute_the_oldest_and_the_newest_run_stay(
    master, monkeypatch, capsys, push,
):
    repo, shas = master
    _github(monkeypatch, dict.fromkeys((shas[0], shas[1], shas[3]), WAITING))
    current = {0: 2, 1: 3, 3: 4}[push]  # In the order they started.
    leaves = ci_turn.yields(repo, shas[push], current, lambda *refs: ci_plan._needs_full_run(
        repo, *refs))
    assert leaves == (push == 1)
    assert "no other run known" not in capsys.readouterr().out, "that line is for a failed look"


@pytest.mark.parametrize(("push", "other", "leaves"), [
    (0, BUSY, True), (0, WAITING, False), (0, DONE, False), (0, None, False),
    (1, BUSY, True), (3, BUSY, False),
], ids=["busy", "nothing-began", "over", "alone", "docs-then-code-ahead", "newest"])
def test_a_push_leaves_its_run_to_a_newer_one_only_while_another_works(
    master, monkeypatch, push, other, leaves,
):
    repo, shas = master
    calls = _github(monkeypatch, {"f" * 40: other} if other else {})
    monkeypatch.setattr(ci_turn.time, "sleep", lambda seconds: None)
    event, output = repo.parent / "event.json", repo.parent / "output"
    before = shas[push - 1] if push else shas[0]
    after = shas[push] if push else shas[1]
    event.write_text(json.dumps({"before": before, "after": after}))
    for name, value in (("EVENT_NAME", "push"), ("EVENT_PATH", event), ("OUTPUT", output),
                        ("RUN_ID", OWN), ("RUN_ATTEMPT", 1)):
        monkeypatch.setenv(f"GITHUB_{name}", str(value))
    monkeypatch.setattr("sys.argv", ["ci_plan", "classify-complete"])
    assert ci_plan.main() == int(leaves)
    assert (("run", "cancel", str(OWN)) in calls) == leaves
    assert output.exists() != leaves, "a run that leaves says nothing about its push"
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert ci_plan.main() == 0, "a run started again by hand always tests"


def test_the_newest_run_stops_those_between_it_and_the_oldest_at_work(master, monkeypatch):
    repo, shas = master
    runs = {shas[0]: BUSY, shas[1]: BUSY, "f" * 40: BUSY, shas[2]: DONE, shas[3]: WAITING}
    calls = _github(monkeypatch, runs)
    own = 2 + list(runs).index(shas[3])
    assert ci_turn.take(repo, shas[3], own, lambda *refs: ci_plan._needs_full_run(repo, *refs))
    assert [call for call in calls if call[0] == "run"] == [("run", "cancel", "3")]


def test_a_run_that_leaves_stops_no_other(master, monkeypatch):
    repo, shas = master
    calls = _github(monkeypatch, dict.fromkeys(shas[:2], BUSY) | {shas[3]: BUSY})
    monkeypatch.setattr(ci_turn.time, "sleep", lambda seconds: None)
    assert not ci_turn.take(repo, shas[1], 3, lambda *refs: ci_plan._needs_full_run(repo, *refs))
    assert [call for call in calls if call[0] == "run"] == [("run", "cancel", "3")]


def test_a_run_that_cannot_cancel_itself_tests_everything(master, monkeypatch):
    repo, _ = master

    def refuse(*_):
        raise RuntimeError("502")

    monkeypatch.setattr(ci_plan.testmon_record, "_gh", refuse)
    assert ci_turn.leave(repo, OWN) is False


def test_newer_pushes_of_text_alone_take_no_run_over(master, monkeypatch):
    repo, shas = master
    _github(monkeypatch, {"f" * 40: BUSY})
    subprocess.run(["git", "push", "-q", "-f", "origin", f"{shas[2]}:master"],  # noqa: S603
                   cwd=repo, check=True)
    assert not ci_turn.yields(repo, shas[1], OWN, lambda *refs: ci_plan._needs_full_run(
        repo, *refs))


def test_a_run_that_cannot_ask_tests_everything(master, monkeypatch):
    repo, shas = master
    monkeypatch.setattr(ci_plan.testmon_record, "_gh",
                        lambda *_: (_ for _ in ()).throw(RuntimeError("down")))
    assert not ci_turn.yields(repo, shas[0], OWN, lambda *_: True)
    assert ci_turn.tested_before(repo, shas[2]) == shas[2]


@pytest.mark.parametrize("left", [
    ("completed", "cancelled", False), ("completed", "cancelled", True), WAITING,
], ids=["left", "timed-out", "not-begun"])
def test_a_full_run_answers_for_the_pushes_without_one(master, monkeypatch, left):
    repo, shas = master
    _github(monkeypatch, {
        shas[0]: DONE, shas[1]: left,
        shas[2]: ("completed", "success", False),
    })
    assert ci_turn.tested_before(repo, shas[2]) == shas[0]


@pytest.mark.parametrize(("push", "conclusion", "began", "code"), [
    (1, "cancelled", False, ci_turn.LATER), (3, "cancelled", False, 1),
    (1, "cancelled", True, 1), (1, "failure", True, 1),
], ids=["left-to-a-newer", "newest", "timed-out", "red"])
def test_a_release_waits_for_the_newer_push_only_when_its_run_was_left(
    master, monkeypatch, push, conclusion, began, code,
):
    repo, shas = master
    _github(monkeypatch, {shas[push]: ("completed", conclusion, began)})
    assert ci_plan._release_verdict(repo, shas[push]) == code


@pytest.mark.parametrize(("newest", "before", "code"), [
    (("completed", "success"), "cancelled", 0), (("completed", "failure"), "cancelled", 1),
    (("queued", None), "cancelled", ci_turn.LATER), (None, "cancelled", 1),
    (("completed", "success"), "failure", 1),
], ids=["newest-passed", "newest-red", "newest-waits", "newest-missing", "earlier-red"])
def test_the_newest_ci_run_answers_for_one_cancelled_before_it(
    master, monkeypatch, newest, before, code,
):
    repo, shas = master
    ci, complete = ci_plan.ci_ledger.WORKFLOWS
    done = {"id": 1, "status": "completed", "conclusion": "success"}
    runs = {
        shas[2]: {complete: done | {"state": "intentional skip", "shards_requested": False}},
        shas[1]: {complete: done | {"state": "executed", "shards_requested": True},
                  ci: done | {"conclusion": before}},
    }
    if newest:
        runs[shas[2]][ci] = {"id": 2, "status": newest[0], "conclusion": newest[1]}
    monkeypatch.setattr(ci_plan, "_base_run", lambda repo, sha: runs[sha])
    assert ci_plan._release_verdict(repo, shas[2]) == code
