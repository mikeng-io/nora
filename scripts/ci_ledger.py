"""Known-red entries and the hosted test evidence they are allowed to cover."""

from __future__ import annotations

import io
import json
import re
import subprocess
import tomllib
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

from scripts import testmon_record

LEDGER = "tests/known_red.toml"
DAYS = 14
BACKEND_REPORT = "backend-acceptance"
NOISE_ARTIFACT = "backend-noise"
NOISE_FILE = "backend-noise.json"
CI_WORKFLOW = ".github/workflows/ci.yml"
COMPLETE_WORKFLOW = ".github/workflows/complete.yml"
WORKFLOWS = (CI_WORKFLOW, COMPLETE_WORKFLOW)
AFFECTED_WORKFLOW = ".github/workflows/affected.yml"
INVENTORY = "inventory.json"
_EXITS = ("pytest-exit", "retry-exit")
MASTER_EVENTS = ("push", "schedule", "workflow_dispatch")
EVIDENCE_ERRORS = (
    KeyError, OSError, RuntimeError, ValueError, ET.ParseError, zipfile.BadZipFile,
    subprocess.SubprocessError,
)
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
    in_shard_retry: bool = False


def collected_node(case: ET.Element) -> str | None:
    recorded = case.find("properties/property[@name='nora_node']")
    return recorded.get("value", "") if recorded is not None else None


def _case_node(case: ET.Element) -> str:
    node = collected_node(case)
    if node is not None:
        if not _node_ok(node):
            raise ValueError("JUnit nora_node is not a repo-relative pytest node ID")
        return node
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


def _results(cases: Iterable[JUnitCase]) -> Results:
    results = Results()
    for case in cases:
        if case.outcome == "failed":
            results.failed.setdefault(case.node, set()).update(case.signatures)
        elif case.outcome == "passed":
            results.passed.add(case.node)
    results.passed.difference_update(results.failed)
    return results


def read_junit(reports: Iterable[bytes]) -> Results:
    cases = [case for data in reports for case in junit_cases(data)]
    if not cases:
        raise ValueError("no collected tests in backend reports")
    return _results(cases)


def inventoried_cases(files: dict[str, bytes]) -> tuple[list[JUnitCase], list[str]]:
    """Cases of a shard that lists its planned files, and the fully deselected ones."""
    inventory = json.loads(files[INVENTORY])
    planned, deselected = inventory["planned"], inventory["deselected"]
    if not all(isinstance(value, list) and all(isinstance(item, str) for item in value)
               for value in (planned, deselected)):
        raise ValueError("shard inventory must list planned and deselected files")
    phases = sorted(name for name in files if re.fullmatch(r"phase-[0-9]+\.xml", name))
    cases = [case for name in phases for case in junit_cases(files[name])]
    reported = {case.node.partition("::")[0] for case in cases}
    if outside := sorted((reported | set(deselected)) - set(planned)):
        raise ValueError(f"shard report lists files outside its plan: {', '.join(outside)}")
    if omitted := sorted(set(planned) - reported - set(deselected)):
        raise ValueError(f"shard report omits planned files: {', '.join(omitted)}")
    return cases, deselected


def _report_bytes(
    files: dict[str, bytes], *, legacy: bool, sharded: bool = False,
) -> Results:
    phases = {name for name in files if re.fullmatch(r"phase-[0-9]+\.xml", name)}
    if INVENTORY in files:
        result = _results(inventoried_cases(files)[0])
    else:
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


def _retry_report_bytes(files: dict[str, bytes]) -> Results | None:
    """What a shard's failed tests did when it ran them again, or None if it did not."""
    phases = sorted(name for name in files if re.fullmatch(r"retry-phase-[0-9]+\.xml", name))
    if not phases and "retry-exit" not in files:
        return None
    if "retry-phase-0.xml" not in phases:
        raise ValueError("shard retry is missing its test phase")
    result = read_junit(files[name] for name in phases)
    if files.get("retry-exit", b"").strip() != (b"1" if result.failed else b"0"):
        raise ValueError("retry exit evidence is missing or disagrees with its JUnit reports")
    return result


def shard_report(files: dict[str, bytes]) -> tuple[Results, Results | None]:
    """A shard's first results, and those of the failed tests it ran once more."""
    initial = _report_bytes(files, legacy=False, sharded=True)
    retry = _retry_report_bytes(files)
    if retry and not retry.passed | retry.failed.keys() <= initial.failed.keys():
        raise ValueError("shard retry reports tests that had not failed")
    return initial, retry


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


def _shard_snapshots(
    names: Iterable[str], current: int, count: int | None = None,
) -> list[dict[int, str]]:
    from scripts.ci_shards import SHARDS

    expected = set(range(SHARDS if count is None else count))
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
        if set(latest) == expected:
            snapshots.append(latest.copy())
    if not snapshots or set(latest) != expected:
        missing = ", ".join(map(str, sorted(expected - set(latest)))) or "none"
        raise ValueError(f"Sharded run is missing shard report evidence (shards {missing})")
    return snapshots


def parse_noise(data: bytes) -> set[str]:
    """Parse a `backend-noise.json` summary into validated pytest node IDs."""
    raw = json.loads(data)
    if not isinstance(raw, dict) or set(raw) != {"noise"} or not isinstance(raw["noise"], list):
        raise ValueError("expected a backend-noise.json object with a noise list")
    nodes = raw["noise"]
    if not all(isinstance(node, str) and _node_ok(node) for node in nodes):
        raise ValueError("backend-noise.json contains an invalid pytest node ID")
    return set(nodes)


def _after_retry(first: Results, retries: Iterable[Results]) -> Results:
    """Replace what each retry decided; a test it skipped keeps its failure."""
    after = Results(
        set(first.passed),
        {node: set(found) for node, found in first.failed.items()},
        in_shard_retry=True,
    )
    for retry in retries:
        for node in retry.passed:
            after.failed.pop(node, None)
        after.passed.update(retry.passed)
        after.failed.update({node: set(found) for node, found in retry.failed.items()})
    after.passed.difference_update(after.failed)
    return after


def _sharded_attempts(
    names: Iterable[str], current: int,
    load: Callable[[str], tuple[Results, Results | None]], count: int | None = None,
) -> list[Results]:
    results = []
    loaded: dict[str, tuple[Results, Results | None]] = {}
    snapshots = _shard_snapshots(names, current, count)
    for snapshot in snapshots:
        total = Results()
        retries = []
        for name in snapshot.values():
            if name not in loaded:
                loaded[name] = load(name)
            report, retry = loaded[name]
            total.passed.update(report.passed)
            total.failed.update(report.failed)
            if retry is not None:
                retries.append(retry)
                # A later attempt that did not run this shard again starts from its retry.
                loaded[name] = _after_retry(report, [retry]), None
        total.passed.difference_update(total.failed)
        results.append(total)
        if retries:
            results.append(_after_retry(total, retries))
    return results


def _local_files(path: Path) -> dict[str, bytes]:
    return {file.name: file.read_bytes() for file in path.rglob("*") if file.is_file()
            and (file.suffix == ".xml" or file.name in (*_EXITS, INVENTORY))}


def _local_report(path: Path, *, sharded: bool = False) -> Results:
    return _report_bytes(_local_files(path), legacy=False, sharded=sharded)


def _local_shard_report(path: Path) -> tuple[Results, Results | None]:
    return shard_report(_local_files(path))


def downloaded_attempts(
    directory: Path, current: int, *, sharded: bool = False, count: int | None = None,
) -> list[Results]:
    """Each attempt's reports; a sharded run needs every one of its `count` shards."""
    if sharded:
        names = [path.name for path in directory.iterdir() if path.is_dir()]
        if not names and any(path.is_file() for path in directory.iterdir()):
            # download-artifact unpacks a lone pattern match into `directory` itself.
            lone = f"{SHARD_REPORT}-0-{current}"
            return _sharded_attempts(
                [lone], current, lambda _: _local_shard_report(directory), count)
        return _sharded_attempts(
            names, current, lambda name: _local_shard_report(directory / name), count)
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
        passed = set(rerun.passed)
        # An in-shard retry reruns only a subset on the same machine; a later attempt clears it.
        if rerun.in_shard_retry and index + 2 < len(attempts):
            passed.update(attempts[index + 2].passed)
        for node, signatures in report.failed.items():
            entry = entries.get(node)
            if entry is None and node in passed:
                verdict.noise.add(node)
            elif entry is None or not signatures <= entry.signatures:
                verdict.red.add(node)
            elif entry.kind == "flaky" and reached(node):
                if node in passed:
                    verdict.noise.add(node)
                else:
                    verdict.red.add(node)
            else:
                verdict.covered.add(node)
    return verdict


def verdict_lines(verdict: Verdict, label: Callable[[str], str] = lambda _: "") -> list[str]:
    return [
        "### Backend ledger",
        f"Verdict: {'red' if verdict.red else 'green'}",
        f"Uncovered or repeated failures: {len(verdict.red)}",
        *(f"- red: {node!r}{label(node)}" for node in sorted(verdict.red)),
        f"Covered failures: {len(verdict.covered)}",
        *(f"- covered: {node!r}" for node in sorted(verdict.covered)),
        f"Noise: {len(verdict.noise)}",
        *(f"- noise: {node!r}" for node in sorted(verdict.noise)),
    ]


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


def _run_order(run: dict) -> tuple[datetime, int]:
    return datetime.fromisoformat(run["created_at"]), run["id"]


def _plan_ran(job: dict) -> bool:
    return job.get("status") == "in_progress" or job.get("conclusion") not in (None, "skipped")


def _complete_push_state(run: dict, jobs: list[dict]) -> str:
    by_name = {job["name"]: job for job in jobs}
    classify = by_name.get("classify", {}).get("conclusion")
    plan = by_name.get("complete-plan", {})
    if classify == "cancelled" and run["status"] != "completed":
        return "undecided"  # Its last job still waits for a machine; how it ended is not yet known.
    if classify in ("failure", "cancelled", "timed_out"):
        return "failure"
    if _plan_ran(plan) and (plan.get("conclusion") != "cancelled" or plan.get("started_at")):
        return "executed"
    if run["status"] != "completed":
        return "undecided"
    if run["conclusion"] == classify == "success" and plan.get("conclusion") == "skipped":
        return "intentional skip"
    return "failure"


class GitHubReports:
    """Read run metadata and reports from the current repository."""

    def __init__(
        self, repo: Path, name: str, gh: Callable | None = None,
    ) -> None:
        self.repo = repo
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", name):
            raise ValueError("expected a GitHub repository name")
        self.name = name
        self.gh = gh if gh is not None else testmon_record._gh

    def _api(self, endpoint: str, *, paginate: bool = False):
        args = ("--paginate", "--slurp") if paginate else ()
        return json.loads(self.gh(self.repo, "api", f"repos/{self.name}/{endpoint}", *args))

    def matches_run(
        self, run: dict, branch: str, events: tuple[str, ...], workflow: str = CI_WORKFLOW,
    ) -> bool:
        return (
            run.get("path") == workflow
            and run.get("event") in events
            and run.get("head_branch") == branch
            and (run.get("head_repository") or {}).get("full_name") == self.name
            and (run.get("repository") or {}).get("full_name") == self.name
        )

    def _master(self, run: dict) -> bool:
        return any(self.matches_run(run, "master", MASTER_EVENTS, path) for path in WORKFLOWS)

    def legacy_artifacts(self, run_id: int) -> list[dict]:
        artifacts = self.artifacts(run_id)
        return sorted(
            (item for name, item in artifacts.items()
             if name == BACKEND_REPORT or attempt_number(name)),
            key=lambda artifact: attempt_number(artifact["name"]),
        )

    def complete_master(self, run: dict) -> bool:
        return self._master(run) and self.complete_level(run)

    def complete_level(self, run: dict) -> bool:
        """Check complete evidence after the caller establishes run provenance."""
        if self.shards_requested(run["id"]):
            return True
        if (run["path"] != CI_WORKFLOW or run["event"] != "workflow_dispatch"
                or run.get("status") != "completed"
                or run.get("conclusion") not in ("success", "failure")):
            return False
        try:
            artifacts = self.legacy_artifacts(run["id"])
            for artifact in artifacts:
                self._archive(artifact)
        except (ValueError, ET.ParseError, zipfile.BadZipFile):
            return False
        return bool(artifacts)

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
        if run["path"] == COMPLETE_WORKFLOW or any(map(shard_attempt, artifacts)):
            return _sharded_attempts(
                artifacts, run["run_attempt"],
                lambda name: self._archive_shard(artifacts[name]),
            )
        legacy = [artifact for name, artifact in artifacts.items()
                  if name == BACKEND_REPORT or attempt_number(name)]
        if run["event"] != "workflow_dispatch" or not legacy:
            raise ValueError(f"run {run_id} has no backend test evidence")
        return [self._archive(artifact) for artifact in sorted(
            legacy, key=lambda artifact: attempt_number(artifact["name"]),
        )]

    def _archive(self, artifact: dict) -> Results:
        files = {Path(name).name: data for name, data in self.report_files(artifact).items()}
        return _report_bytes(files, legacy=artifact["name"] == BACKEND_REPORT)

    def _archive_shard(self, artifact: dict) -> tuple[Results, Results | None]:
        return shard_report({
            Path(name).name: data for name, data in self.report_files(artifact).items()
        })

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
                if name.endswith(".xml") or Path(name).name in _EXITS
            }

    def failed_on_master(self, run_id: int) -> dict[str, set[str | None]]:
        run = self._api(f"actions/runs/{run_id}")
        if (
            run.get("id") != run_id or run.get("status") != "completed"
            or run.get("conclusion") not in ("success", "failure")
            or not self.complete_master(run)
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

    def _jobs(self, run_id: int) -> list[dict]:
        return self._api(f"actions/runs/{run_id}/jobs?per_page=100")["jobs"]

    def shards_requested(self, run_id: int) -> bool:
        return any(job["name"] == "complete-plan" and _plan_ran(job) for job in self._jobs(run_id))

    def base_push_runs(self, sha: str) -> dict[str, dict]:
        query = urlencode({"branch": "master", "event": "push", "head_sha": sha, "per_page": 1})
        runs = {}
        for path in WORKFLOWS:
            workflow = Path(path).name
            listing = self._api(f"actions/workflows/{workflow}/runs?{query}")["workflow_runs"]
            if listing:
                run = listing[0]
                if run.get("head_sha") == sha and self.matches_run(run, "master", ("push",), path):
                    runs[path] = run
        if complete := runs.get(COMPLETE_WORKFLOW):
            state = _complete_push_state(complete, self._jobs(complete["id"]))
            runs[COMPLETE_WORKFLOW] = {
                **complete, "state": state, "shards_requested": state == "executed",
            }
        return runs

    def master_runs(self, current: dict, *, since: date | None = None) -> list[dict]:
        cutoff = _run_order(current)
        runs = {}
        for path in WORKFLOWS:
            endpoint = f"actions/workflows/{Path(path).name}/runs?branch=master"
            if since is None:
                pages = [self._api(f"{endpoint}&per_page=10")]
            else:
                pages = self._api(f"{endpoint}&created=%3E%3D{since}&per_page=100", paginate=True)
            for page in pages:
                for run in page["workflow_runs"]:
                    if (
                        self._master(run) and run["id"] != current["id"]
                        and _run_order(run) < cutoff
                    ):
                        runs[run["id"]] = run
        return sorted(runs.values(), key=_run_order, reverse=True)

    def _noise_artifacts(self) -> dict[int, dict]:
        pages = self._api(f"actions/artifacts?name={NOISE_ARTIFACT}-1&per_page=100", paginate=True)
        found: dict[int, dict] = {}
        for page in pages:
            for artifact in page["artifacts"]:
                run_id = (artifact.get("workflow_run") or {}).get("id")
                if not artifact["expired"] and isinstance(run_id, int):
                    found.setdefault(run_id, artifact)
        return found

    def _noise_nodes(self, artifact: dict) -> set[str]:
        artifact_id = artifact["id"]
        if type(artifact_id) is not int or artifact_id < 1:
            raise ValueError("invalid backend noise artifact ID")
        data = self.gh(
            self.repo, "api", f"repos/{self.name}/actions/artifacts/{artifact_id}/zip", binary=True,
        )
        with zipfile.ZipFile(io.BytesIO(data)) as bundle:
            return parse_noise(bundle.read(NOISE_FILE))

    def candidate_history(
        self, today: date, current: int, attempts: list[Results],
        entries: dict[str, Entry], ledger_at: Callable[[str], dict[str, Entry]],
    ) -> list[RunResult]:
        run = self._api(f"actions/runs/{current}")
        history = [summarize(_run_order(run)[0].date(), attempts, entries)]
        noise_index: dict[int, dict] | None = None

        def noise_for(run_id: int) -> dict | None:
            nonlocal noise_index
            if noise_index is None:
                try:
                    noise_index = self._noise_artifacts()
                except EVIDENCE_ERRORS as exc:
                    print(f"known-red noise index unavailable: {exc}")
                    noise_index = {}
            return noise_index.get(run_id)

        def collect(past_runs: Iterable[dict]) -> None:
            for past in past_runs:
                if past["event"] == "push" and past["conclusion"] == "cancelled":
                    continue  # Stopped for a newer push. It says nothing of any test.
                day = _run_order(past)[0].date()
                if len(history) >= 3 and past["run_attempt"] <= 1:
                    if past["path"] != COMPLETE_WORKFLOW:
                        continue
                    artifact = noise_for(past["id"])
                    if artifact is None:
                        continue
                    try:
                        if not self.complete_level(past):
                            continue
                        if (past["status"] != "completed"
                                or past["conclusion"] not in ("success", "failure")):
                            raise ValueError("complete run did not finish")
                        history.append(RunResult(day, self._noise_nodes(artifact), set()))
                    except EVIDENCE_ERRORS as exc:
                        print(f"known-red history unavailable for run {past['id']}: {exc}")
                        history.append(RunResult(day, set(), set()))
                    continue
                try:
                    if not self.complete_level(past):
                        continue
                    if (past["status"] != "completed"
                            or past["conclusion"] not in ("success", "failure")):
                        raise ValueError("complete run did not finish")
                    history.append(summarize(day, self.attempts(past), ledger_at(past["head_sha"])))
                except EVIDENCE_ERRORS as exc:
                    print(f"known-red history unavailable for run {past['id']}: {exc}")
                    history.append(RunResult(day, set(), set()))

        recent = self.master_runs(run, since=today - timedelta(days=DAYS))
        collect(recent)
        if len(history) < 3:
            seen = {past["id"] for past in recent}
            collect(past for past in self.master_runs(run) if past["id"] not in seen)
        return history
