"""Plan and collect the hosted complete backend suite."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

from scripts import ci_ledger, testmon_record

if TYPE_CHECKING:
    import pytest

NAMED_TEST_FILES = frozenset({
    "tests/infra/test_graph_query_acceptance.py",
    "tests/infra/test_graph_query_cutover.py",
    "tests/infra/test_graph_query_wall_time.py",
    "tests/infra/test_register_stored_rows_wall_time.py",
})

SHARDS = 16
DURATIONS = "test-durations.json"
FAST_CLASS = "fast-class.json"
_FAST_SECONDS = Decimal("0.1")
AFFECTED_RESULT = "affected-result"
# A pytest process given this directory writes which files it selected and deselected.
INVENTORY_ENV = "NORA_SHARD_INVENTORY"
# A shard's files expected to take longest, longest first, one a line. `plan_shards` lists them so.
LONGEST_ENV = "NORA_TEST_LONGEST"
LISTED = 40
# More failures than this in one shard are a broken change, not a flake.
MAX_SHARD_RETRY_NODES = 5
_COMPLETE_GATE = (sys.executable, "-m", "scripts.pytest_gate", "--listed-skips")


def plan_shards(
    files: list[str], count: int, durations: dict[str, float],
) -> list[list[str]]:
    """Place the largest files first, breaking cost ties by file count."""
    if count < 1 or len(files) < count:
        raise ValueError("Each complete shard needs at least one test file")
    known = [durations[file] for file in files if file in durations]
    if any(not math.isfinite(cost) or cost < 0 for cost in known):
        raise ValueError("Invalid recorded test duration")
    default = 0 if known else 1
    costs = {file: durations.get(file, default) for file in files}
    shards: list[list[str]] = [[] for _ in range(count)]
    loads = [0.0] * count
    for file in sorted(files, key=lambda file: (-costs[file], file)):
        shard = min(
            range(count),
            key=lambda index: (loads[index] if costs[file] else 0, len(shards[index])),
        )
        shards[shard].append(file)
        loads[shard] += costs[file]
    return shards


def test_files(repo: Path) -> list[str]:
    return sorted({
        path.relative_to(repo).as_posix()
        for pattern in ("test_*.py", "*_test.py")
        for path in (repo / "tests").rglob(pattern)
    } - NAMED_TEST_FILES)


def publish_plan(repo: Path) -> None:
    from scripts.tool_tests import NIGHTLY

    files = test_files(repo)
    if os.environ.get("GITHUB_EVENT_NAME") == "push":
        files = [file for file in files if file not in NIGHTLY]
    durations = json.loads((repo / DURATIONS).read_text()) if (repo / DURATIONS).exists() else {}
    shards = plan_shards(files, SHARDS, durations)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"matrix={json.dumps(list(range(SHARDS)))}", file=output)
        print(f"shards={json.dumps(shards)}", file=output)


def latest_durations(repo: Path) -> None:
    """Use the last complete master record or the pre-sharding dispatch."""
    name = testmon_record._repo_name(repo)
    for artifact, _ in testmon_record.master_artifacts(repo, name, "complete-durations"):
        data = testmon_record.artifact_file(repo, name, artifact, DURATIONS)
        (repo / DURATIONS).write_bytes(data)
        return

    # Unsharded master dispatches publish duration evidence with their reports.
    reports = ci_ledger.GitHubReports(repo, name)
    runs = json.loads(testmon_record._gh(
        repo, "api", f"repos/{name}/actions/workflows/ci.yml/runs"
        "?branch=master&event=workflow_dispatch&status=completed&per_page=10",
    ))
    for run in runs["workflow_runs"]:
        if not testmon_record._provenance_ok(run, name) or not reports.complete_level(run):
            continue
        for artifact in reversed(reports.legacy_artifacts(run["id"])):
            data = testmon_record.artifact_file(repo, name, artifact, DURATIONS)
            (repo / DURATIONS).write_bytes(data)
            return
    print("No hosted duration record; splitting by file count")


def _retry_failed(bundle: Path, reports: list[Path]) -> None:
    """Run a shard's few failed tests once more; keep only a result the verdict can read."""
    files = {path.name: path.read_bytes() for path in (*reports, bundle / "pytest-exit")}
    failed = sorted(ci_ledger.shard_report(files)[0].failed)
    if not 1 <= len(failed) <= MAX_SHARD_RETRY_NODES:
        return
    with tempfile.TemporaryDirectory() as work:
        manifest, output = Path(work, "failed"), Path(work, "retry")
        manifest.write_text("\n".join(failed) + "\n")
        output.mkdir()
        code = subprocess.run(  # noqa: S603 -- fixed runner and this shard's own test IDs
            [*_COMPLETE_GATE, "--replay", str(manifest), "--junit-dir", str(output)], check=False,
        ).returncode
        print(f"Retried {len(failed)} failed tests of this shard: exit {code}", flush=True)
        if code not in (0, 1):
            return
        retry = {f"retry-{path.name}": path.read_bytes() for path in output.glob("phase-*.xml")}
    retry["retry-exit"] = str(code).encode()
    ci_ledger.shard_report(files | retry)
    for name, data in retry.items():
        (bundle / name).write_bytes(data)


def run_shard(index: int) -> int:
    from scripts import fixture_record

    # Keep package paths contiguous so pytest 9.1 reuses conftest fixture collectors.
    # See https://github.com/pytest-dev/pytest/issues/14635.
    planned = json.loads(os.environ["SHARDS"])[index]
    files = sorted(planned)
    if not files:
        raise ValueError("Complete shard is empty")
    bundle = Path("complete-result")
    bundle.mkdir()
    record = Path(testmon_record.DB_NAME)
    if record.exists():
        raise ValueError("Complete shards require a fresh testmon database")
    result = subprocess.run(  # noqa: S603 -- fixed runner and explicit test paths
        [*_COMPLETE_GATE, "--testmon", "--junit-dir", str(bundle),
         "--fixture-usage", str(bundle / fixture_record.RECORD_NAME), *files],
        check=False, env={**os.environ, LONGEST_ENV: "\n".join(planned[:LISTED])},
    )
    if result.returncode not in (0, 1):
        return result.returncode if result.returncode >= 0 else 128 - result.returncode
    if not record.is_file():
        raise ValueError(f"Shard {index} produced no dependency record")
    usage = fixture_record.FixtureUsage.read(
        bundle / fixture_record.RECORD_NAME, fixture_record.record_key(Path.cwd()),
    )
    if usage.tests.keys() != set(files):
        raise ValueError(f"Shard {index} produced an invalid fixture file inventory")
    reports = sorted(bundle.glob("phase-*.xml"))
    if not reports:
        raise ValueError(f"Shard {index} produced no test reports")
    durations: Counter[str] = Counter()
    for report in reports:
        for case in ET.parse(report).iter("testcase"):  # noqa: S314 -- pytest-owned report
            node = ci_ledger.collected_node(case)
            name = node.partition("::")[0] if node is not None else case.get("file")
            if name not in files:
                raise ValueError(f"Shard {index} produced a report for an unassigned file: {name}")
            durations[name] += float(case.attrib["time"])
    if not durations:
        raise ValueError(f"Shard {index} reported no test cases")
    shutil.copyfile(record, bundle / testmon_record.DB_NAME)
    (bundle / DURATIONS).write_text(json.dumps(durations))
    (bundle / "pytest-exit").write_text(str(result.returncode))
    if result.returncode == 1:
        try:
            _retry_failed(bundle, reports)
        except ci_ledger.EVIDENCE_ERRORS as exc:  # The first failure then stands.
            print(f"Retry of failed tests is unusable: {type(exc).__name__}: {exc}", flush=True)
    return 0


class _Inventory:
    """Record the files this pytest process selected and the files it deselected."""

    def __init__(self, root: Path, output: Path) -> None:
        self.root = root
        self.output = output
        self.deselected: set[str] = set()

    def _file(self, item: pytest.Item) -> str:
        return Path(item.path).relative_to(self.root).as_posix()

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self.deselected.update(map(self._file, items))

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        with tempfile.NamedTemporaryFile(
            "w", dir=self.output, suffix=".json", delete=False,
        ) as record:
            json.dump({
                "selected": sorted({self._file(item) for item in session.items}),
                "deselected": sorted(self.deselected),
            }, record)
        # Tests start pytest themselves; those runs must not load or feed this inventory.
        os.environ.pop(INVENTORY_ENV, None)
        plugins = [name for name in os.environ.get("PYTEST_PLUGINS", "").split(",")
                   if name and name != __name__]
        if plugins:
            os.environ["PYTEST_PLUGINS"] = ",".join(plugins)
        else:
            os.environ.pop("PYTEST_PLUGINS", None)


def pytest_configure(config: pytest.Config) -> None:
    if output := os.environ.get(INVENTORY_ENV):
        config.pluginmanager.register(_Inventory(config.rootpath, Path(output)))


def run_affected_shard(index: int, planned: list[str]) -> int:
    """Run planned files without a record and keep each file's evidence or deselection."""
    # Keep package paths contiguous so pytest 9.1 reuses conftest fixture collectors.
    files = sorted(planned)
    if not files:
        raise ValueError("Affected shard is empty")
    bundle = Path(AFFECTED_RESULT)
    bundle.mkdir()
    selected: set[str] = set()
    deselected: set[str] = set()
    with tempfile.TemporaryDirectory() as seen:
        plugins = filter(None, (os.environ.get("PYTEST_PLUGINS"), "scripts.ci_shards"))
        env = {**os.environ, INVENTORY_ENV: seen, "PYTEST_PLUGINS": ",".join(plugins),
               LONGEST_ENV: "\n".join(planned[:LISTED])}
        code = subprocess.run(  # noqa: S603 -- fixed runner and planned test paths
            [sys.executable, "-m", "scripts.pytest_gate", "--listed-skips",
             "--junit-dir", str(bundle), *files],
            check=False, env=env,
        ).returncode
        if code not in (0, 1, 5):
            return code if code >= 0 else 128 - code
        records = [json.loads(path.read_text()) for path in Path(seen).glob("*.json")]
    if not records:
        raise ValueError(f"Shard {index} recorded no collection")
    for record in records:
        selected.update(record["selected"])
        deselected.update(record["deselected"])
    fully = sorted((deselected - selected) & set(files))
    files_bytes = {path.name: path.read_bytes() for path in bundle.glob("phase-*.xml")}
    files_bytes[ci_ledger.INVENTORY] = json.dumps({"planned": files, "deselected": fully}).encode()
    try:
        # Exit 5 (nothing collected) passes only when every planned file was deselected.
        ci_ledger.inventoried_cases(files_bytes)
    except ValueError as exc:
        raise ValueError(f"Shard {index}: {exc}") from exc
    (bundle / ci_ledger.INVENTORY).write_bytes(files_bytes[ci_ledger.INVENTORY])
    (bundle / "pytest-exit").write_text("1" if code == 1 else "0")
    return 0


def _node_durations(shard: Path) -> dict[str, Decimal]:
    reports = sorted(shard.glob("phase-*.xml"))
    if not reports:
        raise ValueError(f"Missing JUnit reports in {shard.name}")
    durations: dict[str, Decimal] = {}
    for report in reports:
        for case in ET.parse(report).iter("testcase"):  # noqa: S314 -- pytest-owned report
            node = ci_ledger.collected_node(case)
            file, _, test = (node or case.get("file", "")).partition("::")
            if not file.startswith(("tests/unit/", "tests/domain/")):
                continue
            if (
                node is None and case.get("classname") == ""
                and case.find("skipped[@message='collection skipped']") is not None
            ):
                continue
            if not node or not test:
                raise ValueError(f"Missing or invalid nora_node for {file} in {report}")
            seconds = Decimal(case.attrib["time"])
            if not seconds.is_finite() or seconds < 0:
                raise ValueError(f"Invalid JUnit time for {node} in {report}")
            durations[node] = durations.get(node, Decimal(0)) + seconds
    return durations


def fast_class(shards: Iterable[Path]) -> dict[str, list[str]]:
    """Classify exact node IDs by total JUnit time in the selected shards."""
    durations: dict[str, Decimal] = {}
    for shard in shards:
        costs = _node_durations(shard)
        if durations.keys() & costs.keys():
            raise ValueError(f"Overlapping pytest node IDs in {shard.name}")
        durations.update(costs)
    recorded = sorted(durations)
    return {
        "fast": [node for node in recorded if durations[node] < _FAST_SECONDS],
        "recorded": recorded,
    }


def merge_run(directory: Path, repo: Path) -> None:
    """Merge this run's shards over the times earlier runs recorded, where GitHub has them."""
    try:
        latest_durations(repo)
    except Exception as error:  # noqa: BLE001 - times only weigh machines, no verdict needs them
        print(f"earlier times unavailable: {type(error).__name__}")
    merge_shards(directory, repo)


def merge_shards(directory: Path, repo: Path, count: int = SHARDS) -> None:
    """Merge the newest completed attempt of each shard in this run.

    A file this run left out keeps its earlier time, so that a later plan can weigh it.
    """
    from scripts import fixture_record

    bundles: dict[int, tuple[int, Path]] = {}
    for path in sorted(directory.iterdir()):
        parsed = ci_ledger.shard_attempt(path.name)
        if parsed is None:
            raise ValueError(f"Unrecognized complete shard: {path.name}")
        index, attempt = parsed
        if index not in bundles or attempt > bundles[index][0]:
            bundles[index] = attempt, path
    if set(bundles) != set(range(count)):
        raise ValueError("Complete record requires every shard")
    records, codes = [], []
    durations: dict[str, float] = {}
    shards = sorted(path for _, path in bundles.values())
    for path in shards:
        costs = json.loads((path / DURATIONS).read_text())
        if not costs or durations.keys() & costs.keys():
            raise ValueError(f"Missing or overlapping test durations in {path.name}")
        durations.update(costs)
        records.append(path / testmon_record.DB_NAME)
        codes.append(int((path / "pytest-exit").read_text()))
    if any(code not in (0, 1) for code in codes):
        raise ValueError("Complete record requires finished pytest phases")
    classification = fast_class(shards)
    testmon_record.merge(repo, records)
    fixture_record.merge_records(
        (path.with_name(fixture_record.RECORD_NAME) for path in records),
        repo / fixture_record.RECORD_NAME, testmon_record.dep_hash(repo),
    )
    earlier = json.loads((repo / DURATIONS).read_text()) if (repo / DURATIONS).exists() else {}
    durations = {**{file: earlier[file] for file in test_files(repo) if file in earlier},
                 **durations}
    (repo / DURATIONS).write_text(json.dumps(durations, indent=1, sort_keys=True))
    (repo / FAST_CLASS).write_text(json.dumps(classification))


def costliest_files(record: Path) -> list[str]:
    """Report the 20 largest file durations from the current complete run."""
    heading = "### Costliest test files"
    try:
        durations = json.loads((record / DURATIONS).read_bytes())
        if not isinstance(durations, dict) or not all(
            type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0
            for seconds in durations.values()
        ):
            raise ValueError(f"{DURATIONS} is not a map of files to seconds")
        highest = sorted(durations.items(), key=lambda item: (-item[1], item[0]))[:20]
        return [heading, *(f"- {file}: {seconds:.2f} s" for file, seconds in highest)]
    except (OSError, ValueError, OverflowError) as exc:
        return [heading, f"Unavailable: {exc}"]


def summarize(started_at: str) -> None:
    start = datetime.fromisoformat(started_at)
    elapsed = (datetime.now(UTC) - start).total_seconds()
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        print(f"Complete backend wall time through publication: {elapsed / 60:.2f} min",
              file=summary)
