"""Select and replay explicitly named hosted failures."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

from scripts import ci_ledger

_REPORT = "named-acceptance"
_EVENTS = ("push", "schedule", "workflow_dispatch", "pull_request")
_TEST_FILE = re.compile(r"tests/(?:[\w.-]+/)*[\w.-]+\.py")
_PHASE = re.compile(r"phase-[0-9]+\.xml")
_HISTORY_ERRORS = (ValueError, ET.ParseError, zipfile.BadZipFile)


@dataclass(frozen=True)
class Request:
    targets: tuple[str, ...]
    repeat: int
    context: str
    stress: str


def _file(repo: Path, target: str) -> str:
    file, separator, node = target.partition("::")
    path = repo / file
    if (
        not _TEST_FILE.fullmatch(file) or {".", ".."}.intersection(file.split("/"))
        or path.resolve() != path or not path.is_file()
        or (separator and (not node or any(char in node for char in "\r\n\0")))
    ):
        raise ValueError(f"Expected a test file or node ID in this checkout: {target!r}")
    return file


def request(repo: Path, tests: str, repeat: str, context: str, stress: str) -> Request:
    targets = tests.split()
    if not 1 <= len(targets) <= 50:
        raise ValueError("Expected 1-50 whitespace-separated test targets")
    if not re.fullmatch(r"[1-9]|[1-4][0-9]|50", repeat):
        raise ValueError("Expected repeat in 1-50")
    if context not in ("node", "file", "worker") or stress not in ("off", "on"):
        raise ValueError("Expected context node, file or worker and stress off or on")
    for target in targets:
        _file(repo, target)
    return Request(tuple(dict.fromkeys(targets)), int(repeat), context, stress)


@dataclass(frozen=True)
class Group:
    targets: tuple[str, ...]
    source_run: int | None


def _worker_prefix(
    cases: list[ci_ledger.JUnitCase], failure: ci_ledger.JUnitCase,
) -> tuple[str, ...]:
    worker = failure.properties.get("nora_worker")
    if not worker:
        return ()
    try:
        end = int(failure.properties["nora_worker_order"])
        before = sorted(
            (int(case.properties["nora_worker_order"]), case.node)
            for case in cases if case.properties.get("nora_worker") == worker
        )[:end]
    except (KeyError, ValueError):
        return ()
    if end < 1 or end != len(before) or any(order != i for i, (order, _) in enumerate(before, 1)):
        return ()
    nodes = tuple(node for _, node in before)
    return nodes if nodes[-1] == failure.node and len(set(nodes)) == len(nodes) else ()


def _report_attempt(name: str) -> int:
    shard = ci_ledger.shard_attempt(name)
    if shard:
        return shard[1]
    if name in (ci_ledger.BACKEND_REPORT, "backend-acceptance-ory-journey"):
        return 1
    return max(ci_ledger.attempt_number(name, prefix) for prefix in (
        ci_ledger.BACKEND_REPORT, "backend-acceptance-ory-journey", _REPORT,
    ))


class HostedReports(ci_ledger.GitHubReports):
    def failures(
        self, branch: str, now: datetime,
    ) -> Iterator[tuple[int, list[ci_ledger.JUnitCase]]]:
        cutoff = now - timedelta(days=30)
        sources = [(ci_ledger.CI_WORKFLOW, ref) for ref in dict.fromkeys((branch, "master"))]
        sources.append((ci_ledger.COMPLETE_WORKFLOW, "master"))
        if branch != "master":
            sources.append((ci_ledger.AFFECTED_WORKFLOW, branch))
        for workflow, ref in sources:
            query = urlencode({
                "branch": ref, "created": f">={cutoff.date()}",
                "status": "completed", "per_page": 100,
            })
            pages = self._api(
                f"actions/workflows/{Path(workflow).name}/runs?{query}", paginate=True,
            )
            for page in pages:
                for run in page["workflow_runs"]:
                    events = ci_ledger.MASTER_EVENTS if ref == "master" else _EVENTS
                    trusted = self.matches_run(run, ref, events, workflow)
                    if (
                        not trusted
                        or run["status"] != "completed"
                        or run["conclusion"] not in ("success", "failure")
                        or not cutoff <= datetime.fromisoformat(run["created_at"]) <= now
                    ):
                        continue
                    yield from self._run_failures(run["id"], run["run_attempt"])

    def _run_failures(
        self, run_id: int, current: int,
    ) -> Iterator[tuple[int, list[ci_ledger.JUnitCase]]]:
        artifacts = self.artifacts(run_id)
        for name in sorted(artifacts, key=_report_attempt, reverse=True):
            if not 0 < _report_attempt(name) <= current:
                continue
            try:
                files = self.report_files(artifacts[name])
            except _HISTORY_ERRORS as exc:
                print(f"Invalid hosted report in run {run_id}: {exc}", file=sys.stderr)
                continue
            for path, data in sorted(files.items(), reverse=True):
                if not _PHASE.fullmatch(Path(path).name):
                    continue
                try:
                    cases = ci_ledger.junit_cases(data)
                except _HISTORY_ERRORS as exc:
                    print(f"Invalid JUnit phase in run {run_id}: {exc}", file=sys.stderr)
                    continue
                if any(case.outcome == "failed" for case in cases):
                    yield run_id, cases


def select(
    repo: Path, selection: Request, reports: Iterator[tuple[int, list[ci_ledger.JUnitCase]]],
) -> list[Group]:
    ledger_path = repo / ci_ledger.LEDGER
    ledger = ci_ledger.parse_ledger(ledger_path.read_text()) if ledger_path.is_file() else {}
    pending = dict.fromkeys(selection.targets)
    admitted: dict[str, Group] = {}

    def admit(node: str, prefix: tuple[str, ...], run: int | None) -> None:
        file = node.partition("::")[0]
        for target in (node, file):
            if target not in pending:
                continue
            if selection.context == "worker":
                if not prefix:
                    continue
                try:
                    for replay_node in prefix:
                        _file(repo, replay_node)
                except ValueError:
                    continue
                targets = prefix
            else:
                targets = (file if selection.context == "file" else target,)
            admitted[target] = Group(targets, run)
            del pending[target]

    for node in ledger:
        admit(node, (), None)
    if pending:
        for run, cases in reports:
            for case in cases:
                if case.outcome == "failed" and (
                    case.node in pending or case.node.partition("::")[0] in pending
                ):
                    prefix = _worker_prefix(cases, case) if selection.context == "worker" else ()
                    admit(case.node, prefix, run)
            if not pending:
                break
    if pending:
        qualifier = " with recorded worker order" if selection.context == "worker" else ""
        raise ValueError(f"No eligible hosted failure{qualifier} for {list(pending)!r}")
    return list(dict.fromkeys(admitted[target] for target in selection.targets))


def _stop(process: subprocess.Popen) -> None:
    process.kill()
    process.wait()


def _run_group(
    targets: tuple[str, ...], context: str, directory: Path,
) -> tuple[int, dict[str, str]]:
    directory.mkdir(parents=True)
    selector = directory / "targets"
    selector.write_text("\n".join(targets) + "\n")
    command = [sys.executable, "-m", "scripts.pytest_gate", "--junit-dir", str(directory)]
    if context == "file":
        command.extend(["--workers", "1", *targets])
    else:
        command.extend(["--replay", str(selector)])
    code = subprocess.run(command, check=False).returncode  # noqa: S603 — validated pytest targets
    outcomes = {}
    for phase in sorted(directory.glob("phase-*.xml")):
        for case in ci_ledger.junit_cases(phase.read_bytes()):
            if case.node not in outcomes or case.outcome == "failed":
                outcomes[case.node] = case.outcome
    if context != "file":
        outcomes.update({target: "unavailable" for target in targets
                         if "::" in target and target not in outcomes})
    return code, outcomes


def replay(selection: Request, groups: list[Group], output: Path) -> int:
    result = {
        "context": selection.context, "stress": selection.stress,
        "evidence": list(map(asdict, groups)), "repeats": [],
    }
    # Give each worker prefix a fresh process so another prefix cannot affect it.
    batches = [group.targets for group in groups] if selection.context == "worker" else [
        tuple(dict.fromkeys(target for group in groups for target in group.targets)),
    ]
    output.mkdir()
    overall = 0
    with ExitStack() as cleanup:
        if selection.stress == "on":
            for _ in range(4):
                load = subprocess.Popen(["yes"], stdout=subprocess.DEVNULL)  # noqa: S607
                cleanup.callback(_stop, load)
        for repeat in range(1, selection.repeat + 1):
            rows = []
            result["repeats"].append({"repeat": repeat, "groups": rows})
            for index, targets in enumerate(batches, 1):
                directory = output / f"repeat-{repeat:02d}" / f"group-{index:02d}"
                code, cases = _run_group(targets, selection.context, directory)
                rows.append({"targets": targets, "pytest_exit": code, "outcomes": cases})
                (output / "report.json").write_text(json.dumps(result, indent=2) + "\n")
                overall = max(overall, int(code != 0))
                if code not in (0, 1):
                    return overall
    return overall


def cli(command: str, plan: Path, output: Path) -> int:
    repo = Path.cwd()
    if command == "plan":
        if os.environ["GITHUB_REF_TYPE"] != "branch":
            raise ValueError("Named CI requires a branch ref")
        selection = request(repo, *(os.environ[f"NAMED_{name}"] for name in (
            "TESTS", "REPEAT", "CONTEXT", "STRESS",
        )))
        history = HostedReports(repo, os.environ["GITHUB_REPOSITORY"])
        reports = history.failures(os.environ["GITHUB_REF_NAME"], datetime.now(UTC))
        groups = select(repo, selection, reports)
        plan.write_text(json.dumps({
            "request": asdict(selection), "groups": list(map(asdict, groups)),
        }))
        return 0
    data = json.loads(plan.read_text())
    selection = Request(**data["request"])
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        print(
            f"Named CI · context {selection.context} · stress {selection.stress} · "
            f"{selection.repeat} repeats. Per-ID results: named acceptance artifact.",
            file=summary,
        )
    return replay(selection, [Group(**group) for group in data["groups"]], output)
