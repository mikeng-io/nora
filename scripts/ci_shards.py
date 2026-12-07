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
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from scripts import ci_ledger, testmon_record

if TYPE_CHECKING:
    import pytest

SHARDS = 12
DURATIONS = "test-durations.json"
COSTS = "test-costs.json"
AFFECTED_RESULT = "affected-result"
# A pytest process given this directory writes which files it selected and deselected.
INVENTORY_ENV = "NORA_SHARD_INVENTORY"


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
    })


def publish_plan(repo: Path) -> None:
    files = test_files(repo)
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


def run_shard(index: int) -> int:
    from scripts import fixture_record

    # Keep package paths contiguous so pytest 9.1 reuses conftest fixture collectors.
    # See https://github.com/pytest-dev/pytest/issues/14635.
    files = sorted(json.loads(os.environ["SHARDS"])[index])
    if not files:
        raise ValueError("Complete shard is empty")
    bundle = Path("complete-result")
    bundle.mkdir()
    record = Path(testmon_record.DB_NAME)
    if record.exists():
        raise ValueError("Complete shards require a fresh testmon database")
    result = subprocess.run(  # noqa: S603 -- fixed runner and explicit test paths
        [sys.executable, "-m", "scripts.pytest_gate", "--testmon", "--junit-dir",
         str(bundle), "--fixture-usage", str(bundle / fixture_record.RECORD_NAME), *files],
        check=False,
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
            name = case.get("file")
            if name not in files:
                raise ValueError(f"Shard {index} produced a report for an unassigned file: {name}")
            durations[name] += float(case.attrib["time"])
    if not durations:
        raise ValueError(f"Shard {index} reported no test cases")
    shutil.copyfile(record, bundle / testmon_record.DB_NAME)
    (bundle / DURATIONS).write_text(json.dumps(durations))
    (bundle / "pytest-exit").write_text(str(result.returncode))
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
        env = {**os.environ, INVENTORY_ENV: seen, "PYTEST_PLUGINS": ",".join(plugins)}
        code = subprocess.run(  # noqa: S603 -- fixed runner and planned test paths
            [sys.executable, "-m", "scripts.pytest_gate", "--junit-dir", str(bundle), *files],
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


def call_costs(reports: list[Path]) -> dict[str, float]:
    """Read each test's call-phase seconds; a passed or call-failed case must have one."""
    costs: dict[str, float] = {}
    for report in reports:
        missing = set()
        measured = set()
        for case in ET.parse(report).iter("testcase"):  # noqa: S314 -- pytest-owned report
            key = (case.get("file"), case.get("classname"), case.get("name"), case.get("line"))
            properties = {prop.get("name"): prop.get("value", "")
                          for prop in case.findall("properties/property")}
            if "nora_call" not in properties:
                # Only a call report writes <failure> or a bare passed case.
                if case.find("failure") is not None or all(
                    case.find(tag) is None for tag in ("error", "skipped")
                ):
                    missing.add(key)
                continue
            node, seconds = properties.get("nora_node", ""), float(properties["nora_call"])
            if not node or node in costs or not math.isfinite(seconds) or seconds < 0:
                raise ValueError(f"{report.parent.name} has an invalid call cost for {node!r}")
            costs[node] = seconds
            measured.add(key)
        # A failed call and failed teardown get separate elements sharing one cost.
        if unmeasured := missing - measured:
            file, _, name, _ = next(iter(unmeasured))
            raise ValueError(f"{report.parent.name} has no call cost for {file}::{name}")
    return costs


def merge_costs(bundles: list[Path]) -> dict[str, float]:
    costs: dict[str, float] = {}
    for path in bundles:
        shard = call_costs(sorted(path.glob("phase-*.xml")))
        if overlap := costs.keys() & shard.keys():
            raise ValueError(f"Tests reported by two shards: {sorted(overlap)}")
        costs.update(shard)
    return costs


def merge_shards(directory: Path, repo: Path, count: int = SHARDS) -> None:
    """Merge the newest completed attempt of each shard in this run."""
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
    for _, path in sorted(bundles.values(), key=lambda entry: entry[1].name):
        costs = json.loads((path / DURATIONS).read_text())
        if not costs or durations.keys() & costs.keys():
            raise ValueError(f"Missing or overlapping test durations in {path.name}")
        durations.update(costs)
        records.append(path / testmon_record.DB_NAME)
        codes.append(int((path / "pytest-exit").read_text()))
    if any(code not in (0, 1) for code in codes):
        raise ValueError("Complete record requires finished pytest phases")
    costs = merge_costs(sorted((path for _, path in bundles.values()), key=lambda p: p.name))
    testmon_record.merge(repo, records)
    fixture_record.merge_records(
        (path.with_name(fixture_record.RECORD_NAME) for path in records),
        repo / fixture_record.RECORD_NAME, testmon_record.dep_hash(repo),
    )
    (repo / DURATIONS).write_text(json.dumps(durations, indent=1, sort_keys=True))
    (repo / COSTS).write_text(json.dumps(costs, indent=1, sort_keys=True))


def summarize(started_at: str) -> None:
    start = datetime.fromisoformat(started_at)
    elapsed = (datetime.now(UTC) - start).total_seconds()
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        print(f"Complete backend wall time through publication: {elapsed / 60:.2f} min",
              file=summary)
