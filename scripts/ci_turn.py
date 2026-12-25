"""Leave a master push's full test run to a newer push while another full run is at work.

Every merge starts one, of twelve machines. A few merges close together took every machine for
most of an hour. A later push's run tests the same code and more.
"""

from __future__ import annotations

import signal
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scripts import ci_ledger, testmon_record

#: A full run is over long before this, so an older one that still looks unfinished is stuck.
_RECENT = timedelta(hours=1)
#: `scripts.ci_plan release-verdict` answers this while the runs are not over, or were left to a
#: newer push: the release is prepared when a later run ends.
LATER = 3


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed git argv, repo-local
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True,  # noqa: S607
    ).stdout


def _reports(repo: Path) -> ci_ledger.GitHubReports:
    return ci_ledger.GitHubReports(repo, testmon_record._repo_name(repo))


def _at_work(reports: ci_ledger.GitHubReports, current: int) -> int | None:
    """Another push's full run, not ended, that has begun its tests or came before this one."""
    runs = reports._api(
        "actions/workflows/complete.yml/runs?branch=master&event=push&per_page=20",
    )["workflow_runs"]
    since = datetime.now(UTC) - _RECENT
    return next((run["id"] for run in runs if (
        run["id"] != current and run["status"] != "completed"
        and datetime.fromisoformat(run["created_at"]) > since
        # Merges within a minute see no tests begun. The oldest has none before it and stays.
        and (run["id"] < current or reports.shards_requested(run["id"]))
    )), None)


def yields(
    repo: Path, after: str, current: int, needs_full_run: Callable[[str, str], bool],
) -> bool:
    """Whether a newer push will test this one's code while the machines are busy anyway.

    Without a run at work the answer is no, so merges in a row never keep every run from starting.
    """
    try:
        _git(repo, "fetch", "--quiet", "origin", "+refs/heads/master:refs/remotes/origin/master")
        newer = _git(repo, "rev-list", "--first-parent", f"{after}..origin/master").split()
        if not newer:
            return False
        if not any(needs_full_run(before, sha)
                   for before, sha in zip([*newer[1:], after], newer, strict=True)):
            return False
        other = _at_work(_reports(repo), current)
    except Exception as error:  # noqa: BLE001 - a run that cannot tell tests everything
        print(f"no other run known: {type(error).__name__}")
        return False
    if other is None:
        return False
    print(f"master is {len(newer)} commits ahead and run {other} is at work: leaving this one")
    return True


def leave(repo: Path, current: int) -> bool:
    """Cancel this run, which says it proved nothing: a success or a skip would say otherwise."""
    try:
        testmon_record._gh(repo, "run", "cancel", str(current))
    except Exception as error:  # noqa: BLE001 - a run that cannot leave tests everything
        print(f"could not leave: {type(error).__name__}")
        return False
    time.sleep(75)  # The cancel ends this job well before.
    return True


def tested_before(repo: Path, before: str) -> str:
    """The commit a push's full run has to answer from: past the pushes that were left to it."""
    try:
        reports = _reports(repo)
        for sha in _git(
            repo, "rev-list", "--first-parent", "--max-count=20", before,
        ).split():
            complete = reports.base_push_runs(sha).get(ci_ledger.COMPLETE_WORKFLOW, {})
            if (complete.get("state") == "executed"
                    and complete.get("conclusion") != "cancelled"):
                return sha
    except Exception as error:  # noqa: BLE001 - the push's own change is still known
        print(f"earlier full runs unavailable: {type(error).__name__}")
    return before


class NoAnswerInTimeError(Exception):
    """GitHub took longer than the job that asks can wait."""


def holds(verdict: Callable[[], int], seconds: float = 15) -> bool:
    """Whether a release verdict says yes. Without an answer in time it does not."""
    def late(*_: object) -> None:
        raise NoAnswerInTimeError

    before = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        return verdict() == 0
    except Exception as error:  # noqa: BLE001 - what cannot be told is not passed
        print(f"release verdict unavailable: {type(error).__name__}")
        return False
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


def carried_by_a_newer_push(repo: Path, source: str, complete: dict) -> bool:
    """Whether the source's full run stepped aside; the newer push prepares the release.

    A run stopped by its time limit is cancelled too, but it had begun its tests.
    """
    if complete.get("conclusion") != "cancelled" or complete.get("state") != "failure":
        return False
    tip = _git(repo, "ls-remote", "origin", "refs/heads/master").split()
    return bool(tip) and tip[0] != source
