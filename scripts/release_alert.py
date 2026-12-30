"""One Discord message when something that keeps a release back has failed on master.

A red run of CI or Complete stops a release, and so does a failed step of the release itself.
Neither shows anywhere a person looks.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

from scripts import ci_ledger, testmon_record

RELEASE = ".github/workflows/release-please.yml"
IMAGES = ".github/workflows/release-images.yml"
TITLES = {
    ci_ledger.COMPLETE_WORKFLOW: "The full test run failed",
    ci_ledger.CI_WORKFLOW: "The checks on master failed",
    RELEASE: "A release step failed",
    IMAGES: "Building the release failed",
}
_RED = ("failure", "timed_out", "startup_failure")
#: These jobs only sum up the others.
_VERDICTS = ("checks", "complete-verdict")
#: The step that reads the verdict on CI and Complete, and ends red when they are.
_VERDICT_STEP = "Open or update the release PR from the complete unreleased range"
_OUT_OF_TIME = "ran out of time"
_SHOWN = 10
_NAME_CHARS = 200


def _out_of_time(reports: ci_ledger.GitHubReports, job: dict) -> bool:
    """GitHub calls a job that ran out of time cancelled; only its annotation tells."""
    return job["conclusion"] == "cancelled" and any(
        "maximum execution time" in note["message"]
        for note in reports._api(f"check-runs/{job['id']}/annotations")
    )


def _failed_jobs(reports: ci_ledger.GitHubReports, run: dict) -> dict[str, str]:
    jobs = reports._api(
        f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100",
    )["jobs"]
    failed = {}
    for job in jobs:
        if _out_of_time(reports, job):
            failed[job["name"]] = _OUT_OF_TIME
        elif job["conclusion"] in _RED:
            failed[job["name"]] = next(
                (step["name"] for step in job["steps"] if step["conclusion"] in _RED), "failed")
    return failed


def _red_tests(repo: Path, reports: ci_ledger.GitHubReports, run: dict) -> list[str]:
    if run["path"] != ci_ledger.COMPLETE_WORKFLOW:
        return []
    try:
        entries = ci_ledger.parse_ledger((repo / ci_ledger.LEDGER).read_text())
        attempts = reports.attempts(run)
    except ci_ledger.EVIDENCE_ERRORS as exc:
        print(f"red tests unknown: {exc}")
        return []
    return sorted(ci_ledger.compare_attempts(attempts, entries, lambda _: True).red)


def _is_red(run: dict, failed: dict[str, str]) -> bool:
    """GitHub calls a run cancelled when a job of it ran out of time, and when someone ended it."""
    return run["conclusion"] in _RED or (
        run["conclusion"] == "cancelled" and _OUT_OF_TIME in failed.values())


def _repeats_a_red_run(
    reports: ci_ledger.GitHubReports, run: dict, failed: dict[str, str],
) -> bool:
    """Whether this release step only refused a red run, which has its own message."""
    return run["path"] == RELEASE and _VERDICT_STEP in failed.values() and any(
        _is_red(other, _failed_jobs(reports, other))
        for other in reports.base_push_runs(run["head_sha"]).values()
        if other["conclusion"] not in (None, "success")
    )


def _version(reports: ci_ledger.GitHubReports, run: dict) -> str | None:
    if run["event"] == "release":
        return run["head_branch"].removeprefix("v")
    if merged := re.match(r"merge: prepare release v(\S+)", run["head_commit"]["message"]):
        return merged[1]
    owner = reports.name.partition("/")[0]
    branch = "release-please--branches--master--components--nora"
    for pull in reports._api(f"pulls?state=open&head={owner}:{branch}"):
        if f"Release-Candidate: {run['head_sha']}" in (pull["body"] or ""):
            return pull["title"].rpartition(" ")[2]
    return None


def _part(title: str, lines: list[str]) -> str:
    more = [f"… and {len(lines) - _SHOWN} more"] if len(lines) > _SHOWN else []
    return "\n".join(
        [f"**{title}**", *(f"• {line[:_NAME_CHARS]}" for line in lines[:_SHOWN]), *more])


def alert(repo: Path, reports: ci_ledger.GitHubReports, run: dict) -> dict | None:
    """The message's embed, or None when there is nothing to say."""
    if run["path"] in ci_ledger.WORKFLOWS and run.get("event") != "push":
        return None  # Only a push's run of CI or Complete can hold a release back.
    failed = _failed_jobs(reports, run)
    if not _is_red(run, failed) or _repeats_a_red_run(reports, run, failed):
        return None
    tests = _red_tests(repo, reports, run)
    jobs = {name: why for name, why in failed.items() if name not in _VERDICTS}
    if not jobs and not tests:
        jobs = failed
    parts = []
    if tests:
        parts.append(_part(f"Red tests: {len(tests)}", tests))
    if jobs:
        parts.append(_part("Failed jobs", [f"{name}: {why}" for name, why in jobs.items()]))
    return _embed(reports.name, run, parts, _version(reports, run))


def _embed(name: str, run: dict, parts: list[str], version: str | None = None) -> dict:
    attempt = run["run_attempt"]
    subject = run["head_commit"]["message"].partition("\n")[0]
    return {
        "title": TITLES[run["path"]] + (f" · {version}" if version else "")
        + (f" · attempt {attempt}" if attempt > 1 else ""),
        "url": f"{run['html_url']}/attempts/{attempt}",
        "description": "\n\n".join([f"`{run['head_sha'][:9]}` {subject}", *parts]),
        "color": 0xEF4444,
        "footer": {"text": name},
    }


def send(hook: str, embed: dict) -> None:
    """Post one message that pings nobody, and fail when Discord refuses it."""
    request = urllib.request.Request(  # noqa: S310 - the repository's own webhook secret
        hook + "?wait=true",  # Without it Discord answers a refused message with success.
        data=json.dumps({
            "username": "Nora releases", "allowed_mentions": {"parse": []}, "embeds": [embed],
        }).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "nora release-alert"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310
            print("sent", response.status)
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"discord refused: {exc.code} {exc.read().decode()[:500]}") from None


def main() -> None:
    hook = os.environ.get("WEBHOOK", "")
    if not hook:
        raise SystemExit("DISCORD_RELEASE_WEBHOOK is unset; nothing was sent")
    repo = Path.cwd()
    reports = ci_ledger.GitHubReports(repo, testmon_record._repo_name(repo))
    # GitHub hands over the run itself; only one named by hand is asked for.
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    run = event.get("workflow_run") or reports._api(
        f"actions/runs/{int(event['inputs']['run'])}/attempts/{int(event['inputs']['attempt'])}")
    run["path"] = run["path"].partition("@")[0]  # GitHub may add the branch it was read from.
    try:
        embed = alert(repo, reports, run)
    except ci_ledger.EVIDENCE_ERRORS as exc:
        print(f"details unknown: {exc}")  # What fails the release may fail these questions too.
        if run["conclusion"] not in _RED:
            raise SystemExit("unknown whether it ran out of time or was stopped") from exc
        embed = _embed(reports.name, run, [])
    if embed is None:
        print("nothing to say")
    else:
        send(hook, embed)


if __name__ == "__main__":
    main()
