"""Run the recorded fast class and plumbing guards for automatic CI."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple

import pytest

from scripts import affected_tests, ci_ledger, testmon_record
from tests.architecture.test_ci_runs_the_plumbing_guards import PLUMBING_GUARDS

_TEST_LEVELS = ("tests/unit", "tests/domain")
_RECORD = "fast-class.json"
_REPORT = "fast-class-report.json"


def _service_free(node: str) -> bool:
    return node.startswith(tuple(f"{level}/" for level in _TEST_LEVELS))


class FastClass(NamedTuple):
    fast: set[str]
    recorded: set[str]

    @classmethod
    def read(cls, data: bytes) -> FastClass:
        def nodes(value: object) -> set[str]:
            if not isinstance(value, list) or any(
                not isinstance(node, str) or not node.partition("::")[2]
                for node in value
            ):
                raise ValueError("expected a list of exact pytest node IDs")
            return set(value)

        record = json.loads(data)
        fast, recorded = nodes(record["fast"]), nodes(record["recorded"])
        if not fast <= recorded:
            raise ValueError("fast IDs are missing from the recorded inventory")
        if not any(map(_service_free, fast)):
            raise ValueError("record has no fast unit or domain test IDs")
        return cls(fast, recorded)


def _fetch_record(reports: ci_ledger.GitHubReports) -> tuple[int, str, FastClass]:
    since = date.today() - timedelta(days=31)
    pages = reports._api(
        "actions/workflows/complete.yml/runs?branch=master&status=completed"
        f"&created=%3E%3D{since}&per_page=100",
        paginate=True,
    )
    runs = (
        run for page in pages for run in page["workflow_runs"]
        if run.get("path") == ci_ledger.COMPLETE_WORKFLOW
        and testmon_record._provenance_ok(run, reports.name)
    )
    for run in sorted(runs, key=ci_ledger._run_order, reverse=True):
        run_id = run["id"]
        artifact = reports.artifacts(run_id).get("complete-durations")
        if artifact is None:
            continue
        if type(artifact["id"]) is not int or artifact["id"] < 1:
            raise ValueError("invalid complete-durations artifact ID")
        producer = artifact.get("workflow_run")
        if producer is not None and (
            producer.get("id") != run_id or producer.get("head_sha") != run["head_sha"]
        ):
            continue
        if not reports.complete_level(run):
            continue
        try:
            data = testmon_record.artifact_file(reports.repo, reports.name, artifact, _RECORD)
        except KeyError as exc:
            if _RECORD not in str(exc):
                raise
            continue
        return run_id, run["head_sha"], FastClass.read(data)
    raise ValueError(f"no qualifying master complete run published {_RECORD}")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--fast-class-record", type=Path)


@pytest.hookimpl(tryfirst=True, wrapper=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item],
) -> Iterator[None]:
    yield
    record = FastClass.read(config.option.fast_class_record.read_bytes())
    slow = record.recorded - record.fast
    deselected = [
        item for item in items if item.nodeid in slow
        and _service_free(item.nodeid) and item.nodeid.partition("::")[0] not in PLUMBING_GUARDS
    ]
    worker = getattr(config, "workerinput", {}).get("workerid")
    if worker in (None, "gw0"):
        # xdist requires every worker to collect the same selected IDs.
        Path(config.option.xmlpath).with_suffix(".collection.json").write_text(json.dumps({
            "collected": [item.nodeid for item in items],
            "slow": [item.nodeid for item in deselected],
        }))
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        removed = set(deselected)
        items[:] = [item for item in items if item not in removed]


def _python_names(source: str) -> set[str]:
    """Keep unclear or dynamically rebound test declarations in the denominator."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.alias):
            names.add(node.asname or node.name.split(".")[0])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.add(node.value)
    return names


def _deleted_ids(repo: Path, source: str, missing: set[str]) -> set[str]:
    """Prove deletion from the recorded run's common ancestor with this checkout."""
    def git(*args: str) -> str:
        return subprocess.check_output(  # noqa: S603
            ["git", *args], cwd=repo, text=True,  # noqa: S607
        )

    base = git("merge-base", source, "HEAD").strip()
    changed = set(git("diff", "--no-renames", "--name-only", "-z", base, "HEAD", "--", "tests/")
                  .split("\0"))
    old_files = set(git("ls-tree", "-r", "--name-only", "-z", base, "--", "tests/").split("\0"))
    deleted = set()
    files: dict[str, list[tuple[str, str]]] = {}
    for node in missing:
        path, _, qualified = node.partition("::")
        if path in changed & old_files and ci_ledger._node_ok(node):
            name = qualified.split("[", 1)[0].split("::")[-1]
            if name.isidentifier():
                files.setdefault(path, []).append((node, name))
    for path, nodes in files.items():
        current = repo / path
        if current.is_symlink():
            continue
        if not current.exists():
            deleted.update(node for node, _ in nodes)
            continue
        if not current.is_file():
            continue
        try:
            old = {node.name for node in ast.walk(ast.parse(git("show", f"{base}:{path}")))
                   if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
            names = _python_names(current.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeError):
            continue
        deleted.update(node for node, name in nodes if name in old and name not in names)
    return deleted


def _report(
    directory: Path, run_id: int, record: FastClass, rc: int,
    *, source: str | None = None, repo: Path | None = None,
) -> int:
    collected: set[str] = set()
    slow: set[str] = set()
    ran: set[str] = set()
    last_phase_emptied = False
    for inventory in sorted(directory.glob("phase-*.collection.json")):
        phase = json.loads(inventory.read_bytes())
        collected.update(phase["collected"])
        slow.update(phase["slow"])
        xml = inventory.with_suffix("").with_suffix(".xml")
        if xml.is_file():
            ran.update(
                prop.attrib["value"] for prop in ET.parse(xml).iter("property")  # noqa: S314
                if prop.get("name") == "nora_node"
            )
        last_phase_emptied = (
            xml.is_file() and bool(phase["slow"]) and phase["collected"] == phase["slow"]
        )

    missing = record.fast - collected
    try:
        deleted = _deleted_ids(repo, source, missing) if missing and repo and source else set()
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Fast-class deletion evidence unavailable: {exc}", file=sys.stderr)
        deleted = set()
        rc = rc or 1
    missing -= deleted
    expected = record.fast - deleted
    report = {
        "source_run_id": run_id,
        "recorded_fast_ids": len(record.fast),
        "deleted_fast_ids": len(deleted),
        "collected": len(collected),
        "unrecorded_run": sum(_service_free(node) for node in ran - record.recorded),
        "slow_deselected": len(slow),
        "recorded_fast_ids_not_collected": sorted(missing),
    }
    (directory / _REPORT).write_text(json.dumps(report, indent=2) + "\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    counts = {**report, "recorded_fast_ids_not_collected": len(missing)}
    print(f"Fast-class selection: {json.dumps(counts)}", flush=True)
    if summary:
        with Path(summary).open("a") as stream:
            stream.write("### Fast-class selection\n\n")
            for label, value in counts.items():
                stream.write(f"- {label.replace('_', ' ')}: {value}\n")
            if missing:
                stream.write(f"\nMissing recorded fast IDs: {json.dumps(sorted(missing))}\n")
    if rc == pytest.ExitCode.NO_TESTS_COLLECTED and last_phase_emptied and ran:
        rc = 0
    if rc:
        return rc
    if not ran:
        print("Fast-class selection ran no tests", file=sys.stderr)
        return int(pytest.ExitCode.NO_TESTS_COLLECTED)
    if (len(expected) - len(missing)) * 10 < len(expected) * 9:
        print("Fast-class selection collected fewer than 90% of the recorded fast IDs",
              file=sys.stderr)
        return 1
    return 0


def main(reports: ci_ledger.GitHubReports | None = None) -> int:
    repo = Path.cwd()
    try:
        reports = reports or ci_ledger.GitHubReports(repo, testmon_record._repo_name(repo))
        run_id, source_sha, record = _fetch_record(reports)
    except (AttributeError, OSError, RuntimeError, KeyError, TypeError, ValueError,
            zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        print(f"Fast-class record unavailable: {exc}", file=sys.stderr)
        return 1

    results = repo / "backend-results"
    results.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=results) as temporary:
        directory = Path(temporary)
        source = directory / _RECORD
        source.write_text(json.dumps({
            "recorded": sorted(record.recorded), "fast": sorted(record.fast),
        }))
        rc = subprocess.run(  # noqa: S603 — fixed interpreter and local arguments
            [sys.executable, "-m", "scripts.pytest_gate", "--junit-dir", str(directory),
             "--fast-class", str(source), *_TEST_LEVELS, *PLUMBING_GUARDS],
            env={name: value for name, value in os.environ.items() if name != "GH_TOKEN"},
            check=False,
        ).returncode
        verdict = _report(directory, run_id, record, rc, source=source_sha, repo=repo)
        for path in (*directory.glob("phase-*.xml"), directory / _REPORT):
            path.replace(results / path.name)
        return verdict


def text_checks() -> int:
    return subprocess.run(  # noqa: S603 — fixed interpreter and arguments
        [sys.executable, "-m", "scripts.pytest_gate", *affected_tests.TEXT_CHECKS], check=False,
    ).returncode


if __name__ == "__main__":
    sys.exit(text_checks() if sys.argv[1:] == ["text"] else main())
