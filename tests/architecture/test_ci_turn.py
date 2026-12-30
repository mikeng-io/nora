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
        run_attempt=again[0] if again else 1,
    ) for number, (sha, (status, conclusion, _, *again)) in enumerate(runs.items(), start=2)]
    began = [run[2] for run in runs.values()]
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


def _stopped(calls):
    return [int(call[2]) for call in calls if call[0] == "run"]


def _take(repo, sha, current):
    return ci_turn.take(repo, sha, current, lambda *refs: ci_plan._needs_full_run(repo, *refs))


STOPPED = ("in_progress", "cancelled", False)
AGAIN = ("in_progress", None, True, 2)


@pytest.mark.parametrize(("earlier", "stopped"), [
    ([BUSY, BUSY, WAITING], [3, 4]), ([BUSY], []),
    ([STOPPED, BUSY, BUSY], [4]), ([AGAIN, BUSY, BUSY], [4]), ([BUSY, AGAIN, BUSY], [4]),
], ids=["oldest-stays", "alone", "oldest-already-stopped", "oldest-by-hand", "between-by-hand"])
def test_the_newest_run_stops_those_between_it_and_the_oldest_at_work(
    master, monkeypatch, earlier, stopped,
):
    repo, shas = master
    calls = _github(monkeypatch, dict(zip(shas, [*earlier, *[WAITING] * (4 - len(earlier))],
                                          strict=True)))
    assert _take(repo, shas[3], 2 + len(earlier))
    assert _stopped(calls) == stopped


def test_a_run_of_code_the_newest_does_not_hold_is_not_stopped(master, monkeypatch):
    repo, shas = master
    calls = _github(monkeypatch, {shas[0]: BUSY, "f" * 40: BUSY, shas[3]: WAITING})
    assert _take(repo, shas[3], 4)
    assert _stopped(calls) == []


def test_a_run_that_leaves_stops_no_other(master, monkeypatch):
    repo, shas = master
    runs = dict.fromkeys(shas[:3], BUSY)
    calls = _github(monkeypatch, runs | {shas[3]: BUSY})
    monkeypatch.setattr(ci_turn.time, "sleep", lambda seconds: None)
    assert not _take(repo, shas[2], 4)
    assert _stopped(calls) == [4]


@pytest.mark.parametrize(("refused", "asked"), [("api", []), ("run", [3, 4])],
                         ids=["no-answer", "not-taken"])
def test_a_run_that_cannot_stop_another_still_tests(master, monkeypatch, refused, asked):
    repo, shas = master
    _github(monkeypatch, dict.fromkeys(shas, BUSY))
    answer = ci_plan.testmon_record._gh

    calls = []

    def gh(repo, *args):
        calls.append(args)
        if args[0] == refused:
            raise RuntimeError("502")
        return answer(repo, *args)

    monkeypatch.setattr(ci_plan.testmon_record, "_gh", gh)
    assert _take(repo, shas[3], 5)
    assert _stopped(calls) == asked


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
    (1, "cancelled", True, ci_turn.LATER), (3, "cancelled", True, 1),
    (1, "failure", True, ci_turn.BLOCKED),
], ids=["left-to-a-newer", "newest", "stopped-for-a-newer", "newest-timed-out", "red"])
def test_a_release_waits_for_the_newer_push_only_when_its_run_was_left_or_stopped(
    master, monkeypatch, push, conclusion, began, code,
):
    repo, shas = master
    _github(monkeypatch, {shas[push]: ("completed", conclusion, began)})
    assert ci_plan._release_verdict(repo, shas[push]) == code


@pytest.mark.parametrize(("newest", "before", "code"), [
    (("completed", "success"), "cancelled", 0),
    (("completed", "failure"), "cancelled", ci_turn.BLOCKED),
    (("queued", None), "cancelled", ci_turn.LATER), (None, "cancelled", 1),
    (("completed", "success"), "failure", ci_turn.BLOCKED),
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


@pytest.mark.parametrize("workflow", ci_plan.ci_ledger.WORKFLOWS, ids=["ci", "complete"])
@pytest.mark.parametrize(("conclusion", "code"), [
    ("failure", ci_turn.BLOCKED), ("timed_out", ci_turn.BLOCKED),
    ("startup_failure", ci_turn.BLOCKED), ("cancelled", 1), ("action_required", 1),
])
def test_only_a_run_that_ended_red_blocks_the_release_quietly(
    tmp_path, monkeypatch, workflow, conclusion, code,
):
    done = {"id": 1, "status": "completed", "conclusion": "success"}
    runs = {path: done | {"state": "executed", "shards_requested": True}
            for path in ci_plan.ci_ledger.WORKFLOWS}
    runs[workflow] |= {"conclusion": conclusion}
    monkeypatch.setattr(ci_plan, "_git", lambda *_: "a" * 40)  # One commit, still master's tip.
    monkeypatch.setattr(ci_plan, "_base_run", lambda *_: runs)
    monkeypatch.setattr(ci_turn, "carried_by_a_newer_push", lambda *_: False)
    assert ci_plan._release_verdict(tmp_path, "a" * 40) == code
    assert not ci_turn.holds(lambda: code, ci_turn.EARLY)
