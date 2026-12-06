"""Hold each test and test file to its level's cost budget, judged on master's complete runs.

A test's cost is its call-phase seconds (`test-costs.json`); a file's cost is its total
recorded seconds (`test-durations.json`). Tests already costly are baselined; the
baseline file only shrinks, and a violation needs two consecutive over-budget runs.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import subprocess
import sys
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from urllib.parse import urlencode

BASELINE = "tests/budget_baseline.json"
COSTS = "test-costs.json"
DURATIONS = "test-durations.json"
ARTIFACT = "complete-durations"
WORKFLOW = ".github/workflows/complete.yml"
COSTLIEST = 20
KINDS = ("tests", "files")
#: Seconds per test and per file, by the first directory under `tests/`.
LEVELS = {"unit": (0.5, 30.0), "domain": (0.5, 30.0), "infra": (5.0, 60.0),
          "integration": (10.0, 120.0)}
OTHER = (2.0, 60.0)
_REASON = "at or above half its budget on master run {run}, before the budget applied"
#: Listing, download and parse failures: the previous record is unknown, never empty.
ERRORS = (KeyError, OSError, RuntimeError, ValueError, zipfile.BadZipFile,
          subprocess.SubprocessError)


@dataclass(frozen=True)
class Record:
    """One complete run's costs: call seconds per test node, total seconds per file."""

    tests: dict[str, float]
    files: dict[str, float]

    def of(self, kind: str) -> dict[str, float]:
        return self.tests if kind == "tests" else self.files


def budget(kind: str, key: str) -> float:
    """The budget in seconds of a test node id or test file path."""
    parts = PurePosixPath(key.split("::", 1)[0]).parts
    if len(parts) < 2 or parts[0] != "tests":
        raise ValueError(f"not a test under tests/: {key!r}")
    test, file = LEVELS.get(parts[1], OTHER) if len(parts) > 2 else OTHER
    return test if kind == "tests" else file


def _seconds(data: bytes | str, name: str) -> dict[str, float]:
    value = json.loads(data)
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and type(cost) in (int, float) and math.isfinite(cost) and cost >= 0
        for key, cost in value.items()
    ):
        raise ValueError(f"{name} is not a map of names to seconds")
    return {key: float(cost) for key, cost in value.items()}


def read_record(costs: Path, durations: Path) -> Record:
    return Record(_seconds(costs.read_bytes(), COSTS), _seconds(durations.read_bytes(), DURATIONS))


def parse_baseline(text: str) -> dict[str, dict[str, dict]]:
    value = json.loads(text)
    if not isinstance(value, dict) or set(value) != set(KINDS) or not all(
        isinstance(value[kind], dict) and all(
            isinstance(key, str) and isinstance(entry, dict)
            and isinstance(entry.get("reason"), str)
            for key, entry in value[kind].items()
        ) for kind in KINDS
    ):
        raise ValueError(f"{BASELINE} is not {{tests: {{id: {{reason}}}}, files: {{...}}}}")
    return value


@dataclass(frozen=True)
class Judgement:
    classes: dict[str, list[str]]
    violation: bool


def judge(current: Record, previous: Record | None,
          baseline: dict[str, dict[str, dict]]) -> Judgement:
    """Put each over-budget test or file in one class; list removable and stale entries."""
    classes: dict[str, list[str]] = {
        name: [] for name in ("violation", "new", "baselined", "removable", "stale")
    }
    for kind in KINDS:
        now = current.of(kind)
        before = previous.of(kind) if previous is not None else {}
        for key, cost in sorted(now.items()):
            limit = budget(kind, key)
            if cost <= limit:
                continue
            if key in baseline[kind]:
                label = "baselined"
            else:
                label = "violation" if before.get(key, 0.0) > limit else "new"
            classes[label].append(_line(kind, key, cost, limit, before.get(key)))
        if previous is None:
            continue
        for key in sorted(baseline[kind]):
            half = budget(kind, key) / 2
            if key not in now and key not in before:
                classes["stale"].append(f"{kind[:-1]} {key!r}: absent from both records")
            elif now.get(key, half) < half and before.get(key, half) < half:
                classes["removable"].append(
                    f"{kind[:-1]} {key!r}: {now[key]:.2f} s and {before[key]:.2f} s, "
                    f"under half its {2 * half:g} s budget")
    return Judgement(classes, bool(classes["violation"]))


def _line(kind: str, key: str, cost: float, limit: float, before: float | None) -> str:
    previous = "absent" if before is None else f"{before:.2f} s"
    return f"{kind[:-1]} {key!r}: {cost:.2f} s, budget {limit:g} s, previous {previous}"


def costliest(record: Record) -> list[str]:
    files = sorted(record.files.items(), key=lambda item: (-item[1], item[0]))[:COSTLIEST]
    return [f"- {file}: {cost:.2f} s" for file, cost in files]


def _run_order(run: dict) -> tuple[datetime, int]:
    return datetime.fromisoformat(run["created_at"]), run["id"]


class History:
    """Find the previous complete master record through the GitHub API."""

    def __init__(self, repo: Path, name: str, gh: Callable | None = None,
                 published: Callable[[str], bool] | None = None) -> None:
        from scripts import testmon_record

        if not re.fullmatch(r"[\w.-]+/[\w.-]+", name):
            raise ValueError("expected a GitHub repository name")
        self.repo, self.name = repo, name
        self.gh = gh if gh is not None else testmon_record._gh
        self.published = published if published is not None else self._publishes

    def _api(self, endpoint: str):
        return json.loads(self.gh(self.repo, "api", f"repos/{self.name}/{endpoint}"))

    def _publishes(self, sha: str) -> bool:
        # A run whose workflow never uploads the cost file cannot have published it,
        # so its artifact is skipped without a download.
        result = subprocess.run(  # noqa: S603 -- fixed git argv; sha is a validated hex id
            ["git", "grep", "-q", "-F", COSTS, sha, "--", WORKFLOW],  # noqa: S607
            cwd=self.repo, capture_output=True, check=False,
        )
        if result.returncode not in (0, 1):
            raise RuntimeError(f"cannot read {WORKFLOW} at {sha}")
        return result.returncode == 0

    def _runs(self) -> Iterator[dict]:
        page = 1
        while True:
            query = urlencode({"branch": "master", "status": "completed",
                               "per_page": 100, "page": page})
            runs = self._api(f"actions/workflows/{Path(WORKFLOW).name}/runs?{query}")
            if not runs["workflow_runs"]:
                return
            yield from sorted(runs["workflow_runs"], key=_run_order, reverse=True)
            page += 1

    def _qualifies(self, run: dict, current: dict) -> bool:
        head = run.get("head_sha")
        return (
            run["id"] != current["id"] and _run_order(run) < _run_order(current)
            and run.get("path") == WORKFLOW and run.get("head_branch") == "master"
            and run.get("event") in ("push", "schedule")
            and run.get("status") == "completed"
            and run.get("conclusion") in ("success", "failure")
            and (run.get("head_repository") or {}).get("full_name") == self.name
            and (run.get("repository") or {}).get("full_name") == self.name
            and isinstance(head, str) and re.fullmatch(r"[0-9a-f]{40}", head) is not None
        )

    def _record(self, run_id: int) -> Record | None:
        query = urlencode({"name": ARTIFACT, "per_page": 100})
        listing = self._api(f"actions/runs/{run_id}/artifacts?{query}")["artifacts"]
        artifacts = [item for item in listing
                     if item["name"] == ARTIFACT and not item["expired"]]
        if not artifacts:
            return None
        archive = self.gh(self.repo, "api",
                          f"repos/{self.name}/actions/artifacts/{artifacts[0]['id']}/zip",
                          binary=True)
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            if not {COSTS, DURATIONS} <= set(bundle.namelist()):
                return None
            return Record(_seconds(bundle.read(COSTS), COSTS),
                          _seconds(bundle.read(DURATIONS), DURATIONS))

    def previous(self, current_id: int) -> tuple[int, Record] | None:
        """The newest earlier push or schedule run that published both files, or None."""
        current = self._api(f"actions/runs/{current_id}")
        for run in self._runs():
            if not self._qualifies(run, current) or not self.published(run["head_sha"]):
                continue
            record = self._record(run["id"])
            if record is not None:
                return run["id"], record
        return None


def check(repo: Path, costs: Path, durations: Path, history: History | None = None,
          run_id: int | None = None) -> tuple[list[str], bool]:
    """Report this run's budget classes; False when the verdict must not be green."""
    lines = ["### Test cost budget"]
    try:
        current = read_record(costs, durations)
    except ERRORS as exc:
        return [*lines, f"Unavailable: this run's cost record: {exc}"], False
    baseline_path = repo / BASELINE
    try:
        baseline = parse_baseline(baseline_path.read_text()) if baseline_path.exists() else None
    except ERRORS as exc:
        return [*lines, f"Unavailable: {exc}"], False
    try:
        if history is None:
            history = History(repo, os.environ["GITHUB_REPOSITORY"])
        found = history.previous(int(os.environ["GITHUB_RUN_ID"]) if run_id is None else run_id)
    except ERRORS as exc:
        lines += ["Budget verdict: unavailable", f"Unavailable: the previous record: {exc}",
                  "Costliest test files:", *costliest(current)]
        return lines, baseline is None
    previous = None if found is None else found[1]
    judged = judge(current, previous, baseline or {kind: {} for kind in KINDS})
    lines += [
        f"Budget verdict: {'red' if judged.violation and baseline is not None else 'green'}",
        "Previous record: " + ("none, no history yet" if found is None else f"run {found[0]}"),
        "Baseline: " + (BASELINE if baseline is not None else "none, so this run only reports"),
    ]
    for name, entries in judged.classes.items():
        lines += [f"{name.capitalize()}: {len(entries)}", *(f"- {entry}" for entry in entries)]
    lines += ["Costliest test files:", *costliest(current)]
    return lines, not (judged.violation and baseline is not None)


def write_baseline(repo: Path, record: Record, run_id: int) -> Path:
    baseline = {kind: {
        key: {"reason": _REASON.format(run=run_id)}
        for key, cost in sorted(record.of(kind).items()) if cost >= budget(kind, key) / 2
    } for kind in KINDS}
    path = repo / BASELINE
    path.write_text(json.dumps(baseline, indent=2) + "\n")
    return path


def _baseline_at(repo: Path, sha: str) -> dict[str, dict[str, dict]] | None:
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("expected an immutable base commit SHA")

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=repo, text=True)  # noqa: S603,S607

    if not git("ls-tree", sha, "--", BASELINE):
        return None
    return parse_baseline(git("show", f"{sha}:{BASELINE}"))


def baseline_diff(repo: Path, base: str) -> list[str]:
    """Errors in the baseline's change since `base`: it may only lose entries."""
    previous = _baseline_at(repo, base)
    path = repo / BASELINE
    if not path.exists():
        return [] if previous is None else [f"{BASELINE} was deleted; empty it instead"]
    proposed = parse_baseline(path.read_text())
    return [
        f"{kind} entry {key!r} was added without a reason"
        for kind in KINDS for key, entry in proposed[kind].items()
        if (previous is None or key not in previous[kind]) and not entry["reason"].strip()
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Judge and baseline test costs.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "write-baseline"):
        command = commands.add_parser(name)
        command.add_argument("--costs", type=Path, required=True)
        command.add_argument("--durations", type=Path, required=True)
        if name == "write-baseline":
            command.add_argument("--run", type=int, required=True)
    commands.add_parser("baseline-diff").add_argument("--base", required=True)
    args = parser.parse_args(argv)
    repo = Path.cwd()
    if args.command == "check":
        lines, ok = check(repo, args.costs, args.durations)
        print("\n".join(lines))
        return 0 if ok else 1
    if args.command == "write-baseline":
        print(write_baseline(repo, read_record(args.costs, args.durations), args.run))
        return 0
    try:
        errors = baseline_diff(repo, args.base)
    except ERRORS as exc:
        print(f"test cost baseline unavailable: {exc}")
        return 1
    for error in errors:
        print(f"test cost baseline: {error}")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
