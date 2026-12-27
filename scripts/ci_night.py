"""The whole suite on machines that are kept busy, once a night, to find the tests whose result
depends on the machine before one of them stops a release. It holds nothing back."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path

from scripts import ci_ledger, ci_plan, ci_shards, release_alert

_SHOWN = 20
_MOST_CHARS = 4096  # Discord refuses a longer description.


def under_load(command: list[str]) -> int:
    """Run `command` beside one busy process for each processor."""
    with ExitStack() as cleanup:
        for _ in range(os.cpu_count() or 1):
            load = subprocess.Popen(["yes"], stdout=subprocess.DEVNULL)  # noqa: S607
            cleanup.callback(load.wait)
            cleanup.callback(load.kill)
        return subprocess.run(command, check=False).returncode  # noqa: S603 - the workflow's own


def _readable(reports: Path) -> list[ci_ledger.Results]:
    results = []
    for folder in sorted(reports.glob(f"{ci_ledger.SHARD_REPORT}-*")):
        try:
            results.append(ci_ledger._local_report(folder, sharded=True))
        except ci_ledger.EVIDENCE_ERRORS as exc:
            print(f"{folder.name} is unreadable: {exc}")
    return results


def found(reports: Path, attempt: int, needs: dict[str, dict]) -> tuple[list[str], list[str]]:
    """The red tests, and what could not be judged."""
    red = ["the web app: see the run"] if needs["web"]["result"] == "failure" else []
    unknown = [f"{job}: {need['result']}" for job, need in sorted(needs.items())
               if need["result"] not in ("success", *(["failure"] if job == "web" else []))]
    try:
        attempts = ci_ledger.downloaded_attempts(
            reports, attempt, sharded=True, count=ci_shards.SHARDS)
    except ci_ledger.EVIDENCE_ERRORS as exc:
        attempts = _readable(reports)  # One machine that is gone hides nothing of the others.
        unknown.append(f"backend reports: {exc}")
    return [*sorted({node for report in attempts for node in report.failed}), *red], unknown


def _message(red: list[str], unknown: list[str]) -> dict:
    lines = [f"• {line[:200]}" for line in [*red, *unknown][:_SHOWN]]
    more = len(red) + len(unknown) - len(lines)
    return {
        "title": f"Tests that a busy machine turns red: {len(red)}" if red
        else "The nightly run under load is incomplete",
        "url": (f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}"
                f"/actions/runs/{os.environ['GITHUB_RUN_ID']}"),
        "description": "\n".join([
            "No release is held back. Each of these can stop one some day.",
            *([f"{more} more are in the run."] if more else []), "", *lines])[:_MOST_CHARS],
        "color": 0xF59E0B,
        "footer": {"text": os.environ["GITHUB_REPOSITORY"]},
    }


def report() -> int:
    red, unknown = found(
        Path("backend-reports"), int(os.environ["GITHUB_RUN_ATTEMPT"]),
        json.loads(os.environ["NEEDS"]))
    ci_plan._write_run_report([
        "### The suite under load", f"Red tests: {len(red)}", *(f"- {node}" for node in red),
        *(f"- not judged: {what}" for what in unknown)])
    if not red and not unknown:
        return 0
    if hook := os.environ.get("WEBHOOK"):
        release_alert.send(hook, _message(red, unknown))
    return 1


def main() -> int:
    command, *values = sys.argv[1:]
    if command == "load" and values:
        return under_load(values)
    if command == "report" and not values:
        return report()
    raise SystemExit("usage: ci_night load <command...> | report")


if __name__ == "__main__":
    sys.exit(main())
