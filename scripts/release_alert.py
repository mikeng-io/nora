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
            failed[job["name"]] = "ran out of time"
        elif job["conclusion"] in _RED:
            failed[job["name"]] = next(
                (step["name"] for step in job["steps"] if step["conclusion"] in _RED), "failed")
    return failed


def _red_tests(repo: Path, reports: ci_ledger.GitHubReports, run: dict) -> list[str]:
    if run["path"] != ci_ledger.COMPLETE_WORKFLOW:
        return []
    entries = ci_ledger.parse_ledger((repo / ci_ledger.LEDGER).read_text())
    try:
        attempts = reports.attempts(run)
    except ci_ledger.EVIDENCE_ERRORS as exc:
        print(f"red tests unknown: {exc}")
        return []
    return sorted(ci_ledger.compare_attempts(attempts, entries, lambda _: True).red)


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


def _bullets(lines: list[str]) -> list[str]:
    more = [f"… and {len(lines) - _SHOWN} more"] if len(lines) > _SHOWN else []
    return [f"• {line[:_NAME_CHARS]}" for line in lines[:_SHOWN]] + more


def alert(repo: Path, reports: ci_ledger.GitHubReports, run: dict) -> dict | None:
    """The message's embed, or None when there is nothing to say."""
    failed = _failed_jobs(reports, run)
    if run["conclusion"] not in _RED and not (run["conclusion"] == "cancelled" and failed):
        return None
    if run["path"] == RELEASE and any(
        other["conclusion"] in _RED for other in reports.base_push_runs(run["head_sha"]).values()
    ):
        return None  # The verdict refused a red run, which has its own message.
    tests = _red_tests(repo, reports, run)
    jobs = {name: why for name, why in failed.items() if name not in _VERDICTS}
    if not jobs and not tests:
        jobs = failed
    version, attempt = _version(reports, run), run["run_attempt"]
    subject = run["head_commit"]["message"].partition("\n")[0]
    text = [f"`{run['head_sha'][:9]}` {subject}"]
    if tests:
        text += ["", f"**Red tests: {len(tests)}**", *_bullets(tests)]
    if jobs:
        text += ["", "**Failed jobs**", *_bullets([f"{name}: {why}" for name, why in jobs.items()])]
    return {
        "title": TITLES[run["path"]] + (f" · {version}" if version else "")
        + (f" · attempt {attempt}" if attempt > 1 else ""),
        "url": f"{run['html_url']}/attempts/{attempt}",
        "description": "\n".join(text),
        "color": 0xEF4444,
        "footer": {"text": reports.name},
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
    run_id, attempt = int(os.environ["RUN_ID"]), int(os.environ["RUN_ATTEMPT"])
    embed = alert(repo, reports, reports._api(f"actions/runs/{run_id}/attempts/{attempt}"))
    if embed is None:
        print("nothing to say")
    else:
        send(hook, embed)


if __name__ == "__main__":
    main()
