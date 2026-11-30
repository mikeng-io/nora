"""`python -m evals run` selects, then refuses unless an operator approved its run plan."""

import hashlib

import pytest

from evals import runner_cli
from evals.approvals import append_approval


@pytest.fixture
def approvals(tmp_path, monkeypatch):
    state = tmp_path / "state"
    (state / "nora" / "evals").mkdir(parents=True, mode=0o700)
    (state / "nora").chmod(0o700)
    (state / "nora" / "evals").chmod(0o700)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    return state


def _plan(tmp_path, text="generated plan"):
    path = tmp_path / "plan.json"
    path.write_text(text, encoding="utf-8")
    return path, hashlib.sha256(text.encode()).hexdigest()


def test_run_refuses_without_a_run_plan(capsys):
    assert runner_cli.run_main(["--case", "generated.case"]) == 2
    assert "run plan and an operator approval" in capsys.readouterr().err


def test_run_refuses_a_plan_nobody_approved(tmp_path, approvals, capsys):
    plan, _ = _plan(tmp_path)
    assert runner_cli.run_main(["--case", "generated.case", "--plan", str(plan)]) == 2
    assert "the run plan is not approved" in capsys.readouterr().err


def test_run_refuses_a_plan_whose_approval_is_for_other_bytes(tmp_path, approvals, capsys):
    plan, _ = _plan(tmp_path)
    append_approval("plan", hashlib.sha256(b"another plan").hexdigest())
    assert runner_cli.run_main(["--case", "generated.case", "--plan", str(plan)]) == 2
    assert "the run plan is not approved" in capsys.readouterr().err


def test_an_approved_plan_passes_the_guard_to_the_run_plan_stage(tmp_path, approvals, capsys):
    plan, digest = _plan(tmp_path)
    append_approval("plan", digest)
    assert runner_cli.run_main(["--suite", "smoke", "--plan", str(plan)]) == 2
    assert "belongs to the run-plan stage" in capsys.readouterr().err


def test_a_name_that_is_both_a_corpus_and_a_suite_is_refused(
    tmp_path, approvals, capsys, monkeypatch,
):
    corpora = tmp_path / "corpora"
    corpora.mkdir()
    (corpora / "participation.yaml").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(runner_cli, "_CORPORA", corpora)
    plan, digest = _plan(tmp_path)
    append_approval("plan", digest)
    with pytest.raises(SystemExit) as stop:
        runner_cli.run_main(["--suite", "participation", "--plan", str(plan)])
    assert stop.value.code == 2
    assert "names both a corpus and a suite" in capsys.readouterr().err


def test_a_selector_is_one_case_or_one_suite():
    with pytest.raises(SystemExit):
        runner_cli.run_main(["--case", "a", "--suite", "b"])
    with pytest.raises(SystemExit):
        runner_cli.run_main([])
