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


def _look(state, **runs) -> dict:
    """One run of the release workflow while master's own runs stand as given."""
    known = {k: v for k, v in json.loads(state.read_text()).items() if k not in ("red", "later")}
    state.write_text(json.dumps({**known, "pr_calls": [], **runs}))
    run("reset", "-q", "--hard")  # Each run has a machine of its own.
    result = run_plan_shell()
    assert result.returncode == (1 if runs.get("red") else 0), result.stderr
    return json.loads(state.read_text())


def _prepared() -> str:
    return run("ls-remote", "origin", os.environ["PR_HEAD"]).split()[0]


def _push(repo, path: str) -> str:
    run("reset", "-q", "--hard")
    run("switch", "-q", "--detach", "origin/master")
    source = commit(repo, path, "fix: repair a behavior")
    run("push", "-q", "origin", "HEAD:master")
    return source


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


def test_a_first_refusal_does_not_leave_the_release_lying(repo, workflow_repo):
    source = _push(repo, "nora/a.py")
    _look(workflow_repo, later=True)
    state = _look(workflow_repo, refusals=1)
    assert state["pr_calls"] == ["list", "view", "merge", "merge"]
    assert state["queued"] == [{"head": _prepared(), "source": source}]


@pytest.mark.parametrize("runs", [{"later": True}, {"red": True}], ids=["not over", "red"])
def test_master_moving_on_takes_back_the_merge_before_anything_else(repo, workflow_repo, runs):
    _push(repo, "nora/a.py")
    assert _look(workflow_repo)["auto"] == (old := _prepared())

    newer = _push(repo, "nora/b.py")
    state = _look(workflow_repo, **runs)
    assert "auto" not in state
    if "red" in runs:
        assert state["pr_calls"] == ["list", "view", "disable"]
        assert _prepared() == old
        return
    assert state["pr_calls"] == ["list", "view", "disable", "edit"]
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
    with monkeypatch.context() as owner:
        for name, value in {"EVENT": "workflow_dispatch", "RELEASE_BUMP": bump,
                            "RELEASE_CANDIDATE": source}.items():
            owner.setenv(name, value)
        chosen = _look(workflow_repo)
    assert ci_turn.EARLY not in chosen["body"]
    head = _prepared()
    for moved in (False, True):
        if moved:
            _push(repo, "nora/b.py")
        state = _look(workflow_repo, **runs)
        assert (state["pr_calls"], state["auto"], _prepared()) == (["list"], head, head)


def test_a_red_full_run_leaves_it_open_and_unmerged(repo, workflow_repo):
    _push(repo, "nora/a.py")
    _look(workflow_repo, later=True)
    head = _prepared()
    state = _look(workflow_repo, red=True)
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
    for name, value in {"EVENT": "workflow_dispatch", "RELEASE_BUMP": "patch",
                        "RELEASE_CANDIDATE": source,
                        "GIT_COMMITTER_DATE": "2026-01-01T00:05:00Z"}.items():
        monkeypatch.setenv(name, value)
    state = _look(workflow_repo)
    assert _prepared() != head
    assert ci_turn.EARLY not in state["body"]


def test_the_workflow_writes_the_words_its_checks_look_for():
    step = next(s for s in release_workflow()["jobs"]["release-please"]["steps"]
                if s.get("id") == "plan")
    assert step["env"]["EARLY"] == ci_turn.EARLY
