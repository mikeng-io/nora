"""The whole suite on machines that are kept busy and stand still now and then, once a night, to
find the tests whose result depends on the machine before one of them stops a release. It holds
nothing back."""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from scripts import ci_ledger, ci_plan, ci_shards, release_alert

_SHOWN = 20
_MOST_CHARS = 4096  # Discord refuses a longer description.
#: A hosted machine, or one service on it, stands still about this long now and then.
_STILL_SECONDS = 3.0
_BETWEEN_SECONDS = (0.3, 1.2)


def under_load(command: list[str]) -> int:
    """Run `command` beside one busy process for each processor."""
    with ExitStack() as cleanup:
        for _ in range(os.cpu_count() or 1):
            load = subprocess.Popen(["yes"], stdout=subprocess.DEVNULL)  # noqa: S607
            cleanup.callback(load.wait)
            cleanup.callback(load.kill)
        return subprocess.run(command, check=False).returncode  # noqa: S603 - the workflow's own


def _lines(*command: str) -> list[str]:
    done = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    return done.stdout.splitlines()


def _below(top: int) -> list[str]:
    """The processes that `top` started, and theirs."""
    children: dict[str, list[str]] = {}
    for line in _lines("ps", "-eo", "pid=,ppid="):
        pid, parent = line.split()
        children.setdefault(parent, []).append(pid)
    found, left = [], [str(top)]
    while left:
        left += (below := children.get(left.pop(), []))
        found += below
    return found


def _parts(tests: int) -> dict[str, list[str]]:
    """What can stand still by itself: the tests' own processes, and each container's."""
    parts = {"the tests": _below(tests)}
    for line in _lines("docker", "ps", "--format", "{{.ID}} {{.Image}}"):
        container, image = line.split(maxsplit=1)
        parts[image] = _lines("docker", "top", container, "-eo", "pid")[1:]
    return {name: pids for name, pids in parts.items() if pids}


def _signal(name: str, pids: list[str]) -> None:
    # Not `docker pause`: that refuses the commands a test runs in the container.
    subprocess.run(["sudo", "kill", f"-{name}", *pids],  # noqa: S603, S607
                   stderr=subprocess.DEVNULL, check=False)  # some have ended since


def _stand_still(tests: int, over: threading.Event) -> None:
    while not over.wait(random.uniform(*_BETWEEN_SECONDS)):  # noqa: S311 - no secret
        parts = _parts(tests)
        if not parts:
            continue
        # Most tests need the database, few of them any other service.
        kinds = [[name for name in parts if name == "the tests"],
                 [name for name in parts if "pgvector" in name],
                 [name for name in parts if name != "the tests" and "pgvector" not in name]]
        weights = [weight if kind else 0 for weight, kind in zip((2, 2, 1), kinds, strict=True)]
        name = random.choice(random.choices(kinds, weights)[0])  # noqa: S311 - no secret
        print(f"{time.strftime('%H:%M:%S')} {name} stands still", flush=True)
        _signal("STOP", parts[name])
        try:
            over.wait(_STILL_SECONDS)
        finally:
            _signal("CONT", parts[name])


@contextmanager
def standing_still_at_times(tests: int) -> Iterator[None]:
    """Stop one part after another for a moment, while the others and every clock go on."""
    over = threading.Event()
    stops = threading.Thread(target=_stand_still, args=(tests, over))
    stops.start()
    try:
        yield
    finally:
        over.set()
        stops.join()


def with_stops(command: list[str]) -> int:
    with subprocess.Popen(command) as tests, standing_still_at_times(tests.pid):  # noqa: S603
        return tests.wait()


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
    if command == "stops" and values:
        return with_stops(values)
    if command == "report" and not values:
        return report()
    raise SystemExit("usage: ci_night load|stops <command...> | report")


if __name__ == "__main__":
    sys.exit(main())
