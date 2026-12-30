"""What the release channel is told when something keeps a release back, and when nothing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from scripts import ci_ledger, release_alert, testmon_record
from tests.architecture.release_repo import release_workflow
from tests.architecture.test_ci_plan_ledger import NODE, REPO

ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40
STOPPED = "The operation was canceled."
OUT_OF_TIME = "The job has exceeded the maximum execution time of 10m0s"


def _run(path=ci_ledger.COMPLETE_WORKFLOW, **updates):
    return {
        "id": 7, "run_attempt": 1, "path": path, "event": "push", "conclusion": "failure",
        "head_branch": "master", "head_sha": SHA, "html_url": "https://example.test/runs/7",
        "head_commit": {"message": "fix: keep the place\n\nA long body."}, **updates,
    }


def _job(name, conclusion="failure", step="Do it"):
    return {"id": 70, "name": name, "conclusion": conclusion, "steps": [
        {"name": "Set up job", "conclusion": "success"}, {"name": step, "conclusion": conclusion},
    ]}


class _Reports(ci_ledger.GitHubReports):
    """GitHub's answers: the run's jobs, its reports, and how the commit's own runs ended."""

    def __init__(self, jobs, *, red=(), note=STOPPED, pulls=(), beside=None):
        super().__init__(ROOT, REPO, gh=self._answer)
        self.jobs, self.red, self.note, self.pulls = jobs, red, note, pulls
        self.beside = beside or {}

    def _answer(self, repo, command, path, *args):
        endpoint = path.removeprefix(f"repos/{REPO}/")
        if endpoint.startswith("actions/runs/7/attempts/"):
            return json.dumps({"jobs": self.jobs})
        if endpoint == "actions/runs/8/attempts/1/jobs?per_page=100":
            return json.dumps({"jobs": [_job("ory", *self.beside.values())]})
        if endpoint.startswith("pulls?"):
            return json.dumps(list(self.pulls))
        assert endpoint == "check-runs/70/annotations"
        return json.dumps([{"message": self.note}])

    def attempts(self, run):
        if self.red is None:
            raise ValueError("Sharded run is missing shard report evidence")
        return [ci_ledger.Results(failed={node: {"AssertionError"} for node in self.red})]

    def base_push_runs(self, sha):
        assert sha == SHA
        return {path: {"id": 8, "run_attempt": 1, "conclusion": conclusion}
                for path, conclusion in self.beside.items()}


def test_a_red_full_run_names_its_version_commit_and_red_tests_but_not_its_verdict_job():
    pulls = [
        {"title": "chore(master): release 8.0.9", "body": f"Release-Candidate: {'b' * 40}"},
        {"title": "chore(master): release 8.1.2", "body": f"notes\nRelease-Candidate: {SHA}\n"},
    ]
    embed = release_alert.alert(ROOT, _Reports(
        [_job("complete-verdict"), _job("complete-shard (3)", "success")], red=[NODE], pulls=pulls,
    ), _run(run_attempt=2))
    assert embed["title"] == "The full test run failed · 8.1.2 · attempt 2"
    assert embed["url"] == "https://example.test/runs/7/attempts/2"
    assert embed["description"] == (
        f"`{SHA[:9]}` fix: keep the place\n\n**Red tests: 1**\n• {NODE}")


def test_a_full_run_without_its_reports_names_the_jobs_that_failed():
    embed = release_alert.alert(ROOT, _Reports(
        [_job("complete-shard (3)", step="Start Ory"), _job("complete-verdict")], red=None,
    ), _run())
    assert embed["title"] == "The full test run failed"
    assert embed["description"].endswith("**Failed jobs**\n• complete-shard (3): Start Ory")


def test_the_verdict_job_is_named_when_nothing_else_can_be():
    embed = release_alert.alert(
        ROOT, _Reports([_job("complete-verdict", step="Verify")], red=None), _run())
    assert embed["description"].endswith("**Failed jobs**\n• complete-verdict: Verify")


def test_many_red_tests_fit_one_message():
    red = [f"{NODE}[{number:03}-{'x' * 900}]" for number in range(400)]
    embed = release_alert.alert(ROOT, _Reports([_job("complete-verdict")], red=red), _run())
    assert "**Red tests: 400**" in embed["description"]
    assert embed["description"].endswith("… and 390 more")
    assert len(embed["description"]) < 4096


@pytest.mark.parametrize("path", [
    release_alert.RELEASE, release_alert.IMAGES, *ci_ledger.WORKFLOWS])
@pytest.mark.parametrize("conclusion", ["success", "cancelled"])
def test_a_green_or_stopped_run_says_nothing(path, conclusion):
    assert release_alert.alert(
        ROOT, _Reports([_job("release-please", conclusion)]), _run(path, conclusion=conclusion),
    ) is None


@pytest.mark.parametrize("path", release_alert.TITLES)
def test_a_run_with_a_job_out_of_time_is_told_though_github_calls_it_cancelled(path):
    embed = release_alert.alert(
        ROOT, _Reports([_job("ory", "cancelled"), _job("checks")], note=OUT_OF_TIME),
        _run(path, conclusion="cancelled"))
    assert embed["description"].endswith("**Failed jobs**\n• ory: ran out of time")


@pytest.mark.parametrize("path", ci_ledger.WORKFLOWS)
def test_a_run_stopped_for_a_newer_push_says_nothing_though_its_verdict_job_failed(path):
    jobs = [_job("complete-shard (3)", "cancelled"), _job("complete-verdict")]
    assert release_alert.alert(ROOT, _Reports(jobs), _run(path, conclusion="cancelled")) is None


@pytest.mark.parametrize("path", ci_ledger.WORKFLOWS)
@pytest.mark.parametrize(("beside", "note", "step", "told"), [
    ("failure", STOPPED, release_alert._VERDICT_STEP, False),
    ("cancelled", OUT_OF_TIME, release_alert._VERDICT_STEP, False),
    ("cancelled", STOPPED, release_alert._VERDICT_STEP, True),
    ("success", STOPPED, release_alert._VERDICT_STEP, True),
    ("failure", STOPPED, "Publish", True),
])
def test_the_release_step_is_silent_only_when_it_refused_a_run_that_has_its_own_message(
    path, beside, note, step, told,
):
    embed = release_alert.alert(
        ROOT, _Reports([_job("release-please", step=step)], beside={path: beside}, note=note),
        _run(release_alert.RELEASE))
    assert (embed is not None) is told


@pytest.mark.parametrize("path", ci_ledger.WORKFLOWS)
@pytest.mark.parametrize("event", ["workflow_dispatch", "schedule"])
@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure", "cancelled"])
def test_a_run_of_the_checks_that_no_push_started_says_nothing(path, event, conclusion):
    reports = _Reports([_job("ory", conclusion)], note=OUT_OF_TIME)
    reports.gh = lambda *_: pytest.fail("GitHub has nothing to be asked")
    assert release_alert.alert(
        ROOT, reports, _run(path, event=event, conclusion=conclusion)) is None


@pytest.mark.parametrize("path", ci_ledger.WORKFLOWS)
@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure"])
def test_a_red_run_of_a_push_is_still_told(path, conclusion):
    assert release_alert.alert(
        ROOT, _Reports([_job("ory")], red=[]), _run(path, conclusion=conclusion)) is not None


@pytest.mark.parametrize("path", [release_alert.RELEASE, release_alert.IMAGES])
def test_a_release_step_started_by_hand_is_still_told(path):
    assert release_alert.alert(
        ROOT, _Reports([_job("promote")]), _run(path, event="workflow_dispatch")) is not None


def test_no_other_run_is_silent_beside_a_red_one():
    reports = _Reports([_job("build", step=release_alert._VERDICT_STEP)],
                       beside={ci_ledger.CI_WORKFLOW: "failure"})
    assert release_alert.alert(ROOT, reports, _run(release_alert.IMAGES)) is not None


def test_the_step_that_reads_the_verdict_has_the_name_the_message_goes_by():
    steps = release_workflow()["jobs"]["release-please"]["steps"]
    [step] = [step for step in steps if step.get("name") == release_alert._VERDICT_STEP]
    assert "scripts.ci_plan release-verdict" in step["run"]


@pytest.mark.parametrize(("run", "title"), [
    (_run(release_alert.IMAGES, event="release", head_branch="v8.1.2"),
     "Building the release failed · 8.1.2"),
    (_run(release_alert.RELEASE, head_commit={"message": "merge: prepare release v8.1.2 (#9)"}),
     "A release step failed · 8.1.2"),
])
def test_a_release_under_way_is_named_from_its_tag_or_its_merge(run, title):
    assert release_alert.alert(ROOT, _Reports([_job("promote")]), run)["title"] == title


def test_a_run_that_never_started_is_still_told():
    embed = release_alert.alert(
        ROOT, _Reports([]), _run(release_alert.IMAGES, conclusion="startup_failure"))
    assert embed["title"] == "Building the release failed"


@pytest.fixture
def posted(monkeypatch, tmp_path):
    """`main` for one run, while GitHub answers no question; what it posted."""
    def refuse(*_args, **_kwargs):
        raise RuntimeError("gh api failed: HTTP 502")

    def main_for(run):
        (tmp_path / "event.json").write_text(json.dumps({"workflow_run": run}))
        release_alert.main()
        return [(embed["title"], embed["description"]) for embed in sent]

    monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "event.json"))
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("WEBHOOK", "https://example.test/hook")
    monkeypatch.setattr(testmon_record, "_gh", refuse)
    sent = []
    monkeypatch.setattr(release_alert, "send", lambda hook, embed: sent.append(embed))
    return main_for


@pytest.mark.parametrize("suffix", ["", "@master"])
def test_when_github_answers_nothing_the_plain_message_still_goes_out(posted, suffix):
    assert posted(_run(path=ci_ledger.COMPLETE_WORKFLOW + suffix)) == [
        ("The full test run failed", f"`{SHA[:9]}` fix: keep the place")]


def test_a_cancelled_run_that_cannot_be_told_apart_is_a_failure_and_no_quiet_success(posted):
    with pytest.raises(SystemExit, match="ran out of time or was stopped"):
        posted(_run(conclusion="cancelled"))


def test_a_message_without_its_webhook_is_a_failure(monkeypatch):
    monkeypatch.delenv("WEBHOOK", raising=False)
    with pytest.raises(SystemExit, match="nothing was sent"):
        release_alert.main()


def test_the_workflow_hears_every_run_that_can_stop_a_release():
    folder = ROOT / ".github/workflows"
    names = {path: yaml.safe_load((ROOT / path).read_text())["name"]
             for path in release_alert.TITLES}
    workflow = yaml.safe_load((folder / "release-alert.yml").read_text())
    heard = workflow[True]["workflow_run"]
    assert set(heard.pop("workflows")) == set(names.values())
    assert heard == {"types": ["completed"]}, "a branch filter may drop the runs on a tag"
    job = workflow["jobs"]["alert"]
    assert ("github.event.workflow_run.head_repository.full_name == github.repository"
            in job["if"]), "a fork may call its branch master"
    assert '"cancelled"' in job["if"], "a job out of time ends its run as cancelled"
    checkout, say = job["steps"]
    assert "ref" not in checkout["with"], "the webhook is only ever given to master's own code"
    assert "${{" not in say["run"]
