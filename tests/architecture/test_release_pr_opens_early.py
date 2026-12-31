"""The release PR opens while the full run goes, and only a green verdict lets it merge."""

# ruff: noqa: F811 — importing a pytest fixture and then naming it as a test
# parameter is how a fixture is used.

from __future__ import annotations

import json
import os

import pytest

from scripts import ci_turn
from tests.architecture.release_repo import (  # noqa: F401 — fixtures are used by name
    commit,
    plan,
    release_workflow,
    repo,
    run,
    run_plan_shell,
    workflow_repo,
)


def _look(path, **runs) -> dict:
    """One run of the release workflow while master's own runs stand as given."""
    known = {k: v for k, v in json.loads(path.read_text()).items()
             if k not in ("red", "later", "blocked")}
    path.write_text(json.dumps({**known, "pr_calls": [], **runs}))
    run("reset", "-q", "--hard")  # Each run has a machine of its own.
    result = run_plan_shell()
    assert result.returncode == (1 if runs.get("red") else 0), result.stdout + result.stderr
    return json.loads(path.read_text())


def _owner(known, monkeypatch, bump: str, source: str, **runs) -> dict:
    with monkeypatch.context() as owner:
        for name, value in {"EVENT": "workflow_dispatch", "RELEASE_BUMP": bump,
                            "RELEASE_CANDIDATE": source}.items():
            owner.setenv(name, value)
        return _look(known, **runs)


def _prepared() -> str:
    return run("ls-remote", "origin", os.environ["PR_HEAD"]).split()[0]


def _push(repo, path: str) -> str:
    run("reset", "-q", "--hard")
    run("switch", "-q", "--detach", "origin/master")
    source = commit(repo, path, "fix: repair a behavior")
    run("push", "-q", "origin", "HEAD:master")
    return source


@pytest.fixture
def no_wait(tmp_path, monkeypatch):
    sleep = tmp_path / "no-wait/sleep"
    sleep.parent.mkdir()
    sleep.write_text("#!/bin/sh\n")
    sleep.chmod(0o755)
    monkeypatch.setenv("PATH", f"{sleep.parent}{os.pathsep}{os.environ['PATH']}")


def test_the_merge_waits_for_the_green_verdict_on_the_commit_under_it(repo, workflow_repo):
    source = _push(repo, "nora/a.py")
    early = _look(workflow_repo, later=True)
    assert early["pr_calls"] == ["list", "create"]
    assert "auto" not in early
    assert ci_turn.EARLY in early["body"]
    head = _prepared()
    assert run("rev-parse", f"{head}^").strip() == source

    # The first of the two runs has ended: still nothing to merge, and nothing begins again.
    assert _look(workflow_repo, later=True)["pr_calls"] == ["list"]
    assert _prepared() == head

    green = _look(workflow_repo)
    assert green["pr_calls"] == ["list", "view", "merge"]
    assert green["queued"] == [{"head": head, "source": source}]


@pytest.mark.parametrize("refusals", [1, 3])
def test_a_few_refusals_do_not_leave_the_release_lying(repo, workflow_repo, no_wait, refusals):
    source = _push(repo, "nora/a.py")
    _look(workflow_repo, later=True)
    state = _look(workflow_repo, refusals=refusals)
    assert state["pr_calls"] == ["list", "view", *["merge"] * (refusals + 1)]
    assert state["queued"] == [{"head": _prepared(), "source": source}]


def test_a_merge_that_github_keeps_refusing_ends_the_run_red(repo, workflow_repo, no_wait):
    _push(repo, "nora/a.py")
    _look(workflow_repo, later=True)
    with pytest.raises(AssertionError, match="clean status"):
        _look(workflow_repo, refusals=9)
    state = json.loads(workflow_repo.read_text())
    assert state["pr_calls"].count("merge") == 4 and "queued" not in state


@pytest.mark.parametrize(
    "runs", [{"later": True}, {"red": True}, {"blocked": True}],
    ids=["not over", "no verdict", "red run"])
def test_master_moving_on_takes_back_the_merge_before_anything_else(repo, workflow_repo, runs):
    _push(repo, "nora/a.py")
    assert _look(workflow_repo)["auto"] == (old := _prepared())

    newer = _push(repo, "nora/b.py")
    state = _look(workflow_repo, **runs)
    assert "auto" not in state
    if "later" not in runs:
        assert state["pr_calls"] == ["list", "view", "disable"]
        assert _prepared() == old
        return
    assert state["pr_calls"] == ["list", "view", "disable", "view", "edit"]
    assert run("rev-parse", f"{_prepared()}^").strip() == newer
    assert ci_turn.EARLY in state["body"]
    assert _look(workflow_repo)["queued"][-1] == {"head": _prepared(), "source": newer}


@pytest.mark.parametrize("bump", ["minor", "major"])
@pytest.mark.parametrize("runs", [{"later": True}, {}], ids=["not over", "green"])
def test_an_owners_minor_or_major_stays_whatever_master_does(
    repo, workflow_repo, monkeypatch, bump, runs,
):
    source = _push(repo, "nora/a.py")
    _look(workflow_repo, later=True)
    chosen = _owner(workflow_repo, monkeypatch, bump, source)
    assert ci_turn.EARLY not in chosen["body"]
    head = _prepared()
    for moved in (False, True):
        if moved:
            _push(repo, "nora/b.py")
        state = _look(workflow_repo, **runs)
        assert (state["pr_calls"], state["auto"], _prepared()) == (["list"], head, head)


@pytest.mark.parametrize("runs", [{"red": True}, {"blocked": True}], ids=["no verdict", "red run"])
def test_a_verdict_that_is_no_leaves_it_open_and_unmerged(repo, workflow_repo, runs):
    """A red run ends the step green, as it has its own message. Any other no ends it red."""
    _push(repo, "nora/a.py")
    _look(workflow_repo, later=True)
    head = _prepared()
    state = _look(workflow_repo, **runs)
    assert state["number"] == 1
    assert "auto" not in state and "queued" not in state
    assert _prepared() == head


def test_an_owners_patch_on_an_early_release_runs_its_checks_anew(
    repo, workflow_repo, monkeypatch,
):
    source = _push(repo, "nora/a.py")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-01T00:00:00Z")
    _look(workflow_repo, later=True)
    head = _prepared()
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-01-01T00:05:00Z")
    state = _owner(workflow_repo, monkeypatch, "patch", source)
    # The push starts the checks, and by then the text no longer says «early».
    assert state["edits"][-1]["head"] == head
    assert _prepared() != head
    assert ci_turn.EARLY not in state["body"]


def test_no_merge_is_on_while_the_owner_renames_the_release(repo, workflow_repo, monkeypatch):
    """The tag is read from the title: the old commit may not merge under the new one."""
    source = _push(repo, "nora/a.py")
    patch = _look(workflow_repo)["auto"]
    state = _owner(workflow_repo, monkeypatch, "minor", source)
    assert state["edits"] == [
        {"head": patch, "auto": False, "title": "chore(master): release 1.1.0"}]
    assert state["auto"] == _prepared() != patch


def test_a_release_that_merged_meanwhile_is_not_renamed(repo, workflow_repo, monkeypatch):
    source = _push(repo, "nora/a.py")
    _look(workflow_repo)
    head = _prepared()
    with pytest.raises(AssertionError, match="no longer open"):
        _owner(workflow_repo, monkeypatch, "minor", source, state="MERGED")
    assert "edits" not in json.loads(workflow_repo.read_text())
    assert _prepared() == head


def test_a_new_day_does_not_carry_an_owners_merge_to_an_early_release(
    repo, workflow_repo, monkeypatch,
):
    """The changelog has the day, so the next look prepares another commit from the same master."""
    source = _push(repo, "nora/a.py")
    head = _owner(workflow_repo, monkeypatch, "patch", source)["auto"]
    planner = repo / "scripts/release_plan.py"
    planner.write_text(planner.read_text().replace(
        'datetime.now(UTC).strftime("%Y-%m-%d")', '"2099-01-01"'))
    state = _look(workflow_repo, later=True)
    assert _prepared() != head
    assert ci_turn.EARLY in state["body"]
    assert "auto" not in state


def test_a_leftover_patch_holds_no_later_release_back(repo, workflow_repo):
    _push(repo, "nora/a.py")
    _look(workflow_repo, later=True)
    run("reset", "-q", "--hard")
    run("switch", "-q", "--detach", "origin/master")
    for name in (".release-please-manifest.json", "nora/__init__.py", "pyproject.toml", "uv.lock",
                 "CHANGELOG.md"):
        path = repo / name
        path.write_text(path.read_text().replace('"nora"\nversion = "1.0.0"',
                                                 '"nora"\nversion = "1.0.5"')
                        if name == "uv.lock" else path.read_text().replace("1.0.0", "1.0.5"))
    run("commit", "-qam", "chore(master): release 1.0.5")
    run("tag", "v1.0.5")
    run("push", "-q", "origin", "HEAD:master", "v1.0.5")
    _push(repo, "nora/b.py")
    assert _look(workflow_repo)["auto"] == _prepared()
    assert '"1.0.6"' in run("show", f"{_prepared()}:.release-please-manifest.json")


def test_the_workflow_writes_the_words_its_checks_look_for():
    step = next(s for s in release_workflow()["jobs"]["release-please"]["steps"]
                if s.get("id") == "plan")
    assert step["env"]["EARLY"] == ci_turn.EARLY


def test_publishing_gets_one_more_try_and_the_second_failure_counts():
    steps = release_workflow()["jobs"]["release-please"]["steps"]
    first = next(i for i, step in enumerate(steps) if step.get("id") == "release")
    once, more = steps[first:first + 2]
    assert once["continue-on-error"] is True
    assert "continue-on-error" not in more
    assert more["if"] == "steps.release.outcome == 'failure'"
    assert (more["uses"], more["with"]) == (once["uses"], once["with"])
