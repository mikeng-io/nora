"""Known-red entries and the hosted test evidence they are allowed to cover."""

from __future__ import annotations

import io
import json
import re
import tomllib
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from scripts import testmon_record

LEDGER = "tests/known_red.toml"
DAYS = 14
BACKEND_REPORT = "backend-acceptance"
CI_WORKFLOW = ".github/workflows/ci.yml"
_NODE = re.compile(r"tests/(?:[^/\s:]+/)*[^/\s:]+\.py::[^\r\n]+")
_SIGNATURE = re.compile(r"[\w.]+ (?!/)[^\s:]+\.py:[1-9][0-9]*")
_TRACEBACK_LOCATION = re.compile(r"^([^\s:]+\.py):([1-9][0-9]*): ([\w.]+)(?=\s|$)", re.M)
_ISSUE = re.compile(
    r"https://(?:github\.com/[^/\s]+/[^/\s]+/issues/[1-9][0-9]*"
    r"|linear\.app/[^/\s]+/issue/[A-Z][A-Z0-9]*-[1-9][0-9]*(?:/[^/\s]+)?)"
)


@dataclass(frozen=True)
class Entry:
    kind: str
    signatures: frozenset[str]
    cause: str
    owner: str
    added: date
    expires: date
    source_run: int


def _node_ok(node: str) -> bool:
    file, _, _ = node.partition("::")
    return bool(_NODE.fullmatch(node)) and not {".", ".."}.intersection(file.split("/"))


def _entry(node: str, row: dict) -> Entry:
    if not _node_ok(node):
        raise ValueError("expected a repo-relative pytest node ID")
    if set(row) != set(Entry.__dataclass_fields__):
        raise ValueError("expected kind, signatures, cause, owner, added, expires and source_run")
    if row["kind"] not in ("red", "flaky"):
        raise ValueError("kind must be red or flaky")
    signatures = row["signatures"]
    if not isinstance(signatures, list) or not signatures or not all(
        isinstance(value, str) and _SIGNATURE.fullmatch(value)
        and not {".", ".."}.intersection(value.split(" ", 1)[1].split("/"))
        for value in signatures
    ):
        raise ValueError("expected signatures in 'ExceptionType repo/file.py:line' form")
    cause, owner, added, expires, source_run = (
        row[key] for key in ("cause", "owner", "added", "expires", "source_run")
    )
    if not isinstance(cause, str) or not cause.strip() or cause.splitlines() != [cause]:
        raise ValueError("cause must be one nonempty line")
    if not isinstance(owner, str) or not _ISSUE.fullmatch(owner):
        raise ValueError("owner must be a GitHub or Linear issue URL")
    if (
        type(added) is not date or type(expires) is not date
        or not 0 <= (expires - added).days <= DAYS
    ):
        raise ValueError("expires must be from added through added plus 14 days")
    if type(source_run) is not int or source_run < 1:
        raise ValueError("source_run must be a positive CI run ID")
    return Entry(row["kind"], frozenset(signatures), cause, owner, added, expires, source_run)


def parse_ledger(text: str) -> dict[str, Entry]:
    document = tomllib.loads(text)
    if not document:
        return {}
    if set(document) != {"entries"} or not isinstance(document["entries"], dict):
        raise ValueError("expected one [entries.\"test node ID\"] table per entry")
    entries = {}
    for node, row in document["entries"].items():
        try:
            if not isinstance(row, dict):
                raise ValueError("expected an entry table")
            entries[node] = _entry(node, row)
        except ValueError as exc:
            raise ValueError(f"{node!r}: {exc}") from exc
    return entries


def check_ledger(
    base: dict[str, Entry],
    head: dict[str, Entry],
    paths: Iterable[str],
    today: date,
    failed_tests: Callable[[int], dict[str, set[str | None]]],
) -> list[str]:
    expired = {node for node, entry in head.items() if entry.expires < today}
    new = head.keys() - base.keys()
    removed = base.keys() - head.keys()
    unchanged = all(entry == base[node] for node, entry in head.items() if node in base)
    cleanup = (
        set(paths) == {LEDGER}
        and not new and unchanged and removed
        and all(base[node].expires < today for node in removed)
    )
    errors = [f"expired: {node!r}" for node in sorted(expired) if not cleanup]
    errors.extend(
        f"added changed: {node!r}"
        for node in sorted(head.keys() & base.keys()) if head[node].added != base[node].added
    )
    changed_source = {
        node for node in head.keys() & base.keys()
        if head[node].source_run != base[node].source_run
        or not head[node].signatures <= base[node].signatures
    }
    sources: dict[int, dict[str, set[str | None]]] = {}
    for node in sorted(new | changed_source):
        entry = head[node]
        run = entry.source_run
        if run not in sources:
            sources[run] = failed_tests(run)
        if node not in sources[run]:
            errors.append(f"run {run} does not prove a master failure for {node!r}")
        elif not entry.signatures <= sources[run][node]:
            errors.append(f"run {run} does not prove the claimed signatures for {node!r}")
    return errors


@dataclass
class Results:
    passed: set[str] = field(default_factory=set)
    failed: dict[str, set[str | None]] = field(default_factory=dict)


def _case_node(case: ET.Element) -> str:
    file = case.get("file", "")
    classname = case.get("classname", "")
    module = file.removesuffix(".py").replace("/", ".")
    classes = classname.removeprefix(module + ".").replace(".", "::") + "::"
    node = f"{file}::{classes if classname.startswith(module + '.') else ''}{case.get('name', '')}"
    if not _node_ok(node):
        raise ValueError("JUnit testcase lacks a repo-relative pytest node ID")
    return node


def _signature(problem: ET.Element) -> str | None:
    locations = _TRACEBACK_LOCATION.findall(problem.text or "")
    if not locations:
        return None
    file, line, exception = locations[-1]
    return f"{exception} {file}:{line}"


@dataclass(frozen=True)
class JUnitCase:
    node: str
    outcome: str
    signatures: frozenset[str | None]
    properties: dict[str, str]


def junit_cases(data: bytes) -> list[JUnitCase]:
    root = ET.fromstring(data)  # noqa: S314 — GitHub's same-repository pytest artifacts
    if root.tag not in {"testsuites", "testsuite"}:
        raise ValueError("expected a JUnit test suite")
    for suite in root.iter("testsuite"):
        cases = suite.findall("testcase")
        errors = sum(case.find("error") is not None for case in cases)
        failures = sum(case.find("failure") is not None for case in cases)
        if (len(cases), errors, failures) != tuple(
            int(suite.get(key, "-1")) for key in ("tests", "errors", "failures")
        ):
            raise ValueError("incomplete JUnit case counts")
    results = []
    for case in root.iter("testcase"):
        problems = [child for child in case if child.tag in {"failure", "error"}]
        outcome = "skipped" if case.find("skipped") is not None else "passed"
        if problems:
            outcome = "failed"
        properties = {
            prop.get("name", ""): prop.get("value", "")
            for prop in case.findall("properties/property")
        }
        results.append(JUnitCase(
            _case_node(case), outcome, frozenset(map(_signature, problems)), properties,
        ))
    return results


def read_junit(reports: Iterable[bytes]) -> Results:
    results = Results()
    seen = False
    for data in reports:
        for case in junit_cases(data):
            seen = True
            if case.outcome == "failed":
                results.failed.setdefault(case.node, set()).update(case.signatures)
            elif case.outcome == "passed":
                results.passed.add(case.node)
    if not seen:
        raise ValueError("no collected tests in backend reports")
    results.passed.difference_update(results.failed)
    return results


def _report_bytes(
    files: dict[str, bytes], *, legacy: bool, sharded: bool = False,
) -> Results:
    phases = {name for name in files if re.fullmatch(r"phase-[0-9]+\.xml", name)}
    result = read_junit(files[name] for name in sorted(phases))
    if not legacy:
        code = files.get("pytest-exit", b"").strip()
        if code != (b"1" if result.failed else b"0"):
            raise ValueError("pytest exit evidence is missing or disagrees with its JUnit reports")
        if "phase-0.xml" not in phases or (
            not sharded and code == b"0" and "phase-1.xml" not in phases
        ):
            raise ValueError("complete backend run is missing a test phase")
    return result


def attempt_number(artifact: str, prefix: str = BACKEND_REPORT) -> int:
    match = re.fullmatch(rf"{re.escape(prefix)}-([1-9][0-9]*)", artifact)
    return int(match[1]) if match else 0


SHARD_REPORT = BACKEND_REPORT + "-shard"


def shard_attempt(artifact: str) -> tuple[int, int] | None:
    prefix, _, _ = artifact.rpartition("-")
    if not prefix.startswith(f"{SHARD_REPORT}-"):
        return None
    index = prefix.removeprefix(f"{SHARD_REPORT}-")
    if not re.fullmatch(r"0|[1-9][0-9]*", index):
        return None
    attempt = attempt_number(artifact, prefix)
    return (int(index), attempt) if attempt else None


def _shard_snapshots(names: Iterable[str], current: int) -> list[dict[int, str]]:
    from scripts.ci_shards import SHARDS

    by_attempt: dict[int, dict[int, str]] = {}
    for name in names:
        parsed = shard_attempt(name)
        if parsed:
            shard, attempt = parsed
            if attempt <= current:
                by_attempt.setdefault(attempt, {})[shard] = name
    latest: dict[int, str] = {}
    snapshots = []
    for _, shards in sorted(by_attempt.items()):
        latest.update(shards)
        if set(latest) == set(range(SHARDS)):
            snapshots.append(latest.copy())
    if not snapshots or set(latest) != set(range(SHARDS)):
        raise ValueError("Complete run is missing shard report evidence")
    return snapshots


def _sharded_attempts(
    names: Iterable[str], current: int, load: Callable[[str], Results],
) -> list[Results]:
    results = []
    loaded: dict[str, Results] = {}
    for snapshot in _shard_snapshots(names, current):
        total = Results()
        for name in snapshot.values():
            if name not in loaded:
                loaded[name] = load(name)
            report = loaded[name]
            total.passed.update(report.passed)
            total.failed.update(report.failed)
        total.passed.difference_update(total.failed)
        results.append(total)
    return results


def _local_report(path: Path, *, sharded: bool = False) -> Results:
    files = {file.name: file.read_bytes() for file in path.rglob("*") if file.is_file()
             and (file.suffix == ".xml" or file.name == "pytest-exit")}
    return _report_bytes(files, legacy=False, sharded=sharded)


def downloaded_attempts(
    directory: Path, current: int, *, sharded: bool = False,
) -> list[Results]:
    if sharded:
        return _sharded_attempts(
            (path.name for path in directory.iterdir() if path.is_dir()),
            current,
            lambda name: _local_report(directory / name, sharded=True),
        )
    attempts = {}
    for path in directory.iterdir():
        attempt = attempt_number(path.name)
        if path.is_dir() and 0 < attempt <= current:
            attempts[attempt] = _local_report(path)
    if current not in attempts:
        raise ValueError(f"backend report from attempt {current} is missing")
    return [attempts[number] for number in sorted(attempts)]


@dataclass
class Verdict:
    red: set[str] = field(default_factory=set)
    noise: set[str] = field(default_factory=set)
    covered: set[str] = field(default_factory=set)


def compare_attempts(
    attempts: list[Results], entries: dict[str, Entry], reached: Callable[[str], bool],
) -> Verdict:
    verdict = Verdict()
    for index, report in enumerate(attempts):
        rerun = attempts[index + 1] if index + 1 < len(attempts) else Results()
        for node, signatures in report.failed.items():
            entry = entries.get(node)
            if entry is None and node in rerun.passed:
                verdict.noise.add(node)
            elif entry is None or not signatures <= entry.signatures:
                verdict.red.add(node)
            elif entry.kind == "flaky" and reached(node):
                if node not in rerun.passed:
                    verdict.red.add(node)
            else:
                verdict.covered.add(node)
    return verdict


@dataclass(frozen=True)
class RunResult:
    day: date
    noise: set[str]
    passed: set[str]


def summarize(day: date, attempts: list[Results], entries: dict[str, Entry]) -> RunResult:
    verdict = compare_attempts(attempts, entries, lambda _: True)
    failed = {node for report in attempts for node in report.failed}
    return RunResult(day, verdict.noise, attempts[-1].passed - failed)


def candidates(
    runs: list[RunResult], entries: dict[str, Entry], today: date,
) -> tuple[list[str], list[str]]:
    events = Counter(
        node for run in runs if 0 <= (today - run.day).days <= DAYS for node in run.noise
    )
    flaky = sorted(node for node, count in events.items() if count >= 2 and node not in entries)
    removals = sorted(
        node for node in entries if len(runs) >= 3 and all(node in run.passed for run in runs[:3])
    )
    return flaky, removals


def run_day(run: dict) -> date:
    return date.fromisoformat(run["created_at"][:10])


class GitHubReports:
    """Read run metadata and reports from the current repository."""

    def __init__(
        self, repo: Path, name: str, gh: Callable = testmon_record._gh,
    ) -> None:
        self.repo = repo
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", name):
            raise ValueError("expected a GitHub repository name")
        self.name = name
        self.gh = gh

    def _api(self, endpoint: str, *, paginate: bool = False):
        args = ("--paginate", "--slurp") if paginate else ()
        return json.loads(self.gh(self.repo, "api", f"repos/{self.name}/{endpoint}", *args))

    def matches_run(self, run: dict, branch: str, events: tuple[str, ...]) -> bool:
        return (
            run.get("path") == CI_WORKFLOW
            and run.get("event") in events
            and run.get("head_branch") == branch
            and (run.get("head_repository") or {}).get("full_name") == self.name
            and (run.get("repository") or {}).get("full_name") == self.name
        )

    def _master(self, run: dict) -> bool:
        return self.matches_run(run, "master", ("push", "schedule", "workflow_dispatch"))

    def artifacts(self, run_id: int) -> dict[str, dict]:
        if type(run_id) is not int or run_id < 1:
            raise ValueError("invalid source run ID")
        pages = self._api(f"actions/runs/{run_id}/artifacts?per_page=100", paginate=True)
        return {
            artifact["name"]: artifact for page in pages for artifact in page["artifacts"]
            if not artifact["expired"]
        }

    def attempts(self, run: dict) -> list[Results]:
        run_id = run["id"]
        artifacts = self.artifacts(run_id)
        if run["event"] in ("push", "schedule") or any(map(shard_attempt, artifacts)):
            return _sharded_attempts(
                artifacts, run["run_attempt"],
                lambda name: self._archive(artifacts[name], sharded=True),
            )
        legacy = [artifact for name, artifact in artifacts.items()
                  if name == BACKEND_REPORT or attempt_number(name)]
        if not legacy:
            raise ValueError(f"run {run_id} has no backend test evidence")
        return [self._archive(artifact) for artifact in sorted(
            legacy, key=lambda artifact: attempt_number(artifact["name"]),
        )]

    def _archive(self, artifact: dict, *, sharded: bool = False) -> Results:
        files = {Path(name).name: data for name, data in self.report_files(artifact).items()}
        return _report_bytes(files, legacy=artifact["name"] == BACKEND_REPORT, sharded=sharded)

    def report_files(self, artifact: dict) -> dict[str, bytes]:
        artifact_id = artifact["id"]
        if type(artifact_id) is not int or artifact_id < 1:
            raise ValueError("invalid backend artifact ID")
        data = self.gh(
            self.repo, "api", f"repos/{self.name}/actions/artifacts/{artifact_id}/zip", binary=True,
        )
        with zipfile.ZipFile(io.BytesIO(data)) as bundle:
            return {
                name: bundle.read(name) for name in bundle.namelist()
                if name.endswith(".xml") or Path(name).name == "pytest-exit"
            }

    def failed_on_master(self, run_id: int) -> dict[str, set[str | None]]:
        run = self._api(f"actions/runs/{run_id}")
        if (
            run.get("id") != run_id or not self._master(run)
            or run.get("status") != "completed"
            or run.get("conclusion") not in ("success", "failure")
        ):
            return {}
        try:
            attempts = self.attempts(run)
        except ValueError:
            return {}
        failed: dict[str, set[str | None]] = {}
        for report in attempts:
            for node, signatures in report.failed.items():
                failed.setdefault(node, set()).update(signatures)
        return failed

    def shards_requested(self, run_id: int) -> bool:
        listing = self._api(f"actions/runs/{run_id}/jobs?per_page=100")
        return any(job["name"] == "complete-plan" and job["conclusion"] != "skipped"
                   for job in listing["jobs"])

    def run_day(self, run_id: int) -> date:
        return run_day(self._api(f"actions/runs/{run_id}"))

    def master_runs(self, today: date, before_number: int) -> list[dict]:
        endpoint = "actions/workflows/ci.yml/runs?branch=master"
        since = today - timedelta(days=DAYS)
        pages = self._api(f"{endpoint}&created=%3E%3D{since}&per_page=100", paginate=True)
        recent = {
            run["id"]: run for page in pages for run in page["workflow_runs"]
            if run["run_number"] < before_number and self._master(run)
        }
        if len(recent) < 2:
            listing = self._api(f"{endpoint}&per_page=10")
            recent.update({
                run["id"]: run for run in listing["workflow_runs"]
                if run["run_number"] < before_number and self._master(run)
            })
        return sorted(recent.values(), key=lambda run: run["run_number"], reverse=True)
