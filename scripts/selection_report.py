"""Measure static selection against a pinned per-file duration record."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from statistics import median, quantiles
from types import SimpleNamespace
from unittest.mock import patch

from scripts import affected_tests as selector
from scripts.fixture_record import FixtureUsage
from scripts.testmon_record import RepoWideCause, dep_hash


@contextmanager
def _static_snapshot(repo: Path, usage: FixtureUsage) -> Iterator[None]:
    # All selections in a report use the same checkout. Cache its scan, graph
    # and fixture index, while running the real per-change selection rules.
    build_dependencies = selector.TestDependencies
    dependencies = None
    state = selector.FixtureState(repo, usage)
    # No execution record: each module counts as an import-time change.
    unrecorded = SimpleNamespace(tests_of=lambda path: set(), changed=lambda path: (set(), True))

    def dependency_index(*args):
        nonlocal dependencies
        if dependencies is None:
            dependencies = build_dependencies(*args)
        return dependencies

    with (
        patch.object(selector, "_executions", lambda repo: unrecorded),
        patch.object(selector, "_scan_tests", cache(selector._scan_tests)),
        patch.object(selector, "_import_graph", cache(selector._import_graph)),
        patch.object(selector, "_fixture_state", lambda repo: state),
        patch.object(selector, "TestDependencies", dependency_index),
    ):
        yield


def _pinned_bytes(path: Path, expected_sha256: str) -> bytes:
    source = path.read_bytes()
    actual_sha256 = hashlib.sha256(source).hexdigest()
    if actual_sha256 != expected_sha256.lower():
        raise ValueError(
            f"{path.name} SHA-256 mismatch: expected {expected_sha256}, got {actual_sha256}",
        )
    return source


def _read_durations(path: Path, expected_sha256: str) -> dict[str, float]:
    durations = json.loads(_pinned_bytes(path, expected_sha256))
    if not isinstance(durations, dict) or any(
        type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0
        for seconds in durations.values()
    ):
        raise ValueError("durations must map test paths to finite, nonnegative seconds")
    return durations


def measure(
    repo: Path, durations: dict[str, float], fixture_usage: FixtureUsage,
) -> dict[str, int | float]:
    durations = {path: cost for path, cost in durations.items()
                 if path not in fixture_usage.deselected}
    total = math.fsum(durations.values())
    if total <= 0:
        raise ValueError("duration record has no positive suite cost")
    modules = sorted((repo / "nora").rglob("*.py"))
    if not modules:
        raise ValueError("no production modules under nora/")
    shares = []
    all_count = 0
    with _static_snapshot(repo, fixture_usage):
        collectible = {path for path in selector._scan_tests(repo) if selector.collectible(path)}
        for module in modules:
            targets = selector.select([module.relative_to(repo).as_posix()], repo)
            if targets == selector.ALL:
                all_count += 1
                selected = collectible
                seconds = total
            elif isinstance(targets, list):
                files = {target.partition("::")[0] for target in targets}
                directories = tuple(f"{target}/" for target in files if not target.endswith(".py"))
                selected = files | {path for path in collectible if path.startswith(directories)}
                seconds = math.fsum(cost for path, cost in durations.items()
                                    if path in selected or path.startswith(directories))
            else:
                raise ValueError(f"unexpected selection for {module}: {targets!r}")
            missing = (selected & collectible) - durations.keys() - fixture_usage.deselected
            if missing:
                raise ValueError(f"Missing duration for {module.relative_to(repo)} targets: "
                                 + ", ".join(sorted(missing)))
            shares.append(100 * seconds / total)
    return {
        "modules": len(modules),
        "median_pct": median(shares),
        "p75_pct": quantiles(shares, n=4, method="inclusive")[2] if len(shares) > 1 else shares[0],
        "all": all_count,
    }


def _cause_rows(durations: dict[str, float], usage: FixtureUsage) -> list[dict]:
    tests: dict[RepoWideCause, list[str]] = defaultdict(list)
    for path, reads in usage.reads.items():
        for cause in reads.causes:
            tests[cause].append(path)
    costs = {path: cost for path, cost in durations.items() if path not in usage.deselected}
    total = math.fsum(costs.values())
    rows = []
    for cause, paths in sorted(tests.items()):
        if missing := set(paths) - costs.keys() - usage.deselected:
            raise ValueError("Missing duration for repo-wide tests: " + ", ".join(sorted(missing)))
        seconds = math.fsum(costs.get(path, 0) for path in paths)
        rows.append({
            "cause": cause._asdict(),
            "files": sorted(paths),
            "seconds": seconds,
            "suite_pct": 100 * seconds / total,
            "only_cause_seconds": math.fsum(
                costs.get(path, 0) for path in paths if usage.reads[path].causes == {cause}
            ),
        })
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--durations", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--fixture-usage", type=Path, required=True)
    parser.add_argument("--fixture-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        durations = _read_durations(args.durations, args.sha256)
        data = _pinned_bytes(args.fixture_usage, args.fixture_sha256)
        usage = FixtureUsage.decode(json.loads(data), dep_hash(selector.ROOT))
        report = {
            **measure(selector.ROOT, durations, usage),
            "repo_wide_causes": _cause_rows(durations, usage),
        }
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
