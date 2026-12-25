"""Plan, run and judge the affected level: the tests a ready pull request reaches."""

from __future__ import annotations

import contextlib
import functools
import json
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from scripts import (
    affected_tests,
    ci_ledger,
    ci_plan,
    ci_shards,
    testmon_record,
    tool_tests,
)

PLAN_ARTIFACT = "affected-selection"
PLAN_FILE = "plan.json"
REPORTS = "backend-reports"
SHARD_JOB = "affected-shard"
# A part of the suite gets this many times its share of machines, so it ends sooner than ALL.
FINENESS = 2
PLAN_JOB = "affected-plan"
DEPENDENCY_RECORD = "dependency record"
FIXTURE_RECORD = "fixture record"


def _fetch_records(repo: Path, within: str | None = None) -> list[str]:
    """Install master's records for this tree; name each one that could not be fetched."""
    missing = []
    if testmon_record.fetch(repo, within=within) is None:
        missing.append(DEPENDENCY_RECORD)
    if testmon_record.fetch_fixtures(repo, within=within) is None:
        missing.append(FIXTURE_RECORD)
    return missing


def _fetch_earlier(repo: Path, within: str | None = None) -> None:
    testmon_record.fetch_fixtures(repo, within=within, earlier=True)


def _hosted_durations(repo: Path) -> object:
    ci_shards.latest_durations(repo)
    path = repo / ci_shards.DURATIONS
    return json.loads(path.read_text()) if path.is_file() else None


@dataclass(frozen=True)
class Sources:
    fetch_records: Callable[[Path], list[str]] = _fetch_records
    fetch_earlier: Callable[[Path], None] = _fetch_earlier
    durations: Callable[[Path], object] = _hosted_durations
    select: Callable[[list[str], Path], list[str] | str] = affected_tests.select
    release: Callable[[Path, dict], bool] = ci_plan.release_eligible


def usable_durations(raw: object) -> dict[str, float] | None:
    """A duration record the shard count may trust, or None."""
    if not isinstance(raw, dict) or not raw or not all(
        isinstance(path, str) and type(seconds) in (int, float)
        and math.isfinite(seconds) and seconds >= 0
        for path, seconds in raw.items()
    ):
        return None
    return raw if math.fsum(raw.values()) > 0 else None


def shard_count(files: int, selected: float | None, suite: float | None) -> int:
    if not files:
        return 0
    if selected is None or not suite:
        return min(ci_shards.SHARDS, files)
    share = math.ceil(FINENESS * ci_shards.SHARDS * selected / suite)
    return max(1, min(ci_shards.SHARDS, files, share))


def expand(selection: list[str] | str, repo: Path) -> list[str]:
    """The test files a selection runs: ALL, files, and every file under a directory."""
    suite = ci_shards.test_files(repo)
    if selection == affected_tests.ALL:
        return suite
    files: set[str] = set()
    for target in selection:
        path = target.partition("::")[0].rstrip("/")
        if path in ci_shards.NAMED_TEST_FILES:
            continue
        if (repo / path).is_dir():
            files.update(file for file in suite if file.startswith(path + "/"))
        elif (repo / path).is_file():
            files.add(path)
        else:
            raise ValueError(f"selected target does not exist: {target}")
    return sorted(files)


def _all_cause(paths: list[str]) -> str:
    for path in paths:
        if affected_tests._stays_all(path):
            return f"{path} selects every test"
    return "the selector returned ALL"


def selection_before(
    repo: Path, paths: list[str], base: str,
) -> tuple[list[str] | str, str | None]:
    """What a pull request with this diff would select from the records `base` had.

    The second value says why the answer is a fallback to ALL, when it is one.
    """
    selection, cause = _select(repo, paths, Sources(
        fetch_records=functools.partial(_fetch_records, within=base),
        fetch_earlier=functools.partial(_fetch_earlier, within=base),
    ))
    if selection != affected_tests.ALL and affected_tests.text_only(paths, repo):
        selection = sorted({*selection, *affected_tests.TEXT_CHECKS})  # `contracts` runs these.
    return selection, None if any(map(affected_tests._stays_all, paths)) else cause


def _select(repo: Path, paths: list[str], sources: Sources) -> tuple[list[str] | str, str | None]:
    missing = sources.fetch_records(repo)
    needing = [path for path in paths if affected_tests.needs_record(path)]
    if missing and needing:
        return affected_tests.ALL, f"{' and '.join(missing)} unavailable for {needing[0]}"
    if DEPENDENCY_RECORD in missing and FIXTURE_RECORD in missing:
        # One run publishes both, so one missing alone is a failed download, not a new key.
        # Nothing here changes code a test runs, and what a test opens outlives a package bump.
        sources.fetch_earlier(repo)
    try:
        selection = sources.select(paths, repo)
        if selection != affected_tests.ALL and affected_tests.text_only(paths, repo):
            with contextlib.suppress(FileNotFoundError):  # No record: the selector's scan answers.
                selection = affected_tests.page_tests(list(selection), paths, repo)
    except Exception as exc:  # noqa: BLE001 -- a selector failure never narrows the run
        return affected_tests.ALL, f"selector failed: {type(exc).__name__}: {exc}"
    if selection == affected_tests.ALL:
        return selection, _all_cause(paths)
    return list(selection), None


def plan(repo: Path, event: dict, sources: Sources | None = None) -> dict:
    """Select, expand and shard one pull request's affected tests."""
    sources = sources or Sources()
    pull = event["pull_request"]
    result: dict = {
        "base": pull["base"]["sha"], "head": pull["head"]["sha"], "release": False,
        "changed": [], "selection": [], "cause": None, "suite_files": 0,
        "suite_seconds": None, "selected_seconds": None, "durations": None,
        "seconds": {}, "unrecorded": [], "shards": [], "night": [],
    }
    if sources.release(repo, event):
        result["release"] = True
        return result
    try:
        result["changed"] = affected_tests.git_changed_paths(
            repo, result["base"], head=result["head"],
        )
        selection, cause = _select(repo, result["changed"], sources)
    except Exception as exc:  # noqa: BLE001 -- an unreadable diff selects everything
        selection, cause = affected_tests.ALL, f"changed paths unavailable: {exc}"
    try:
        files = expand(selection, repo)
    except (OSError, ValueError) as exc:
        selection, cause = affected_tests.ALL, str(exc)
        files = expand(selection, repo)
    night = tool_tests.left_to_the_night(files, result["changed"])
    files = [file for file in files if file not in night]
    result.update(selection=selection, cause=cause, night=sorted(night))
    suite = ci_shards.test_files(repo)
    result["suite_files"] = len(suite)
    try:
        durations = usable_durations(sources.durations(repo))
        reason = None if durations else "the duration record is empty, invalid or sums to zero"
    except Exception as exc:  # noqa: BLE001 -- no trusted record splits by file count
        durations, reason = None, f"the duration record is unavailable: {exc}"
    if durations is None:
        result["durations"] = reason
        count = shard_count(len(files), None, None)
        result["shards"] = ci_shards.plan_shards(files, count, {}) if count else []
        return result
    mean = math.fsum(durations.values()) / len(durations)
    costs = {file: durations.get(file, mean) for file in {*suite, *files}}
    result["suite_seconds"] = math.fsum(costs[file] for file in suite)
    result["selected_seconds"] = math.fsum(costs[file] for file in files)
    result["seconds"] = {file: costs[file] for file in files}
    result["unrecorded"] = sorted(file for file in files if file not in durations)
    count = shard_count(len(files), result["selected_seconds"], result["suite_seconds"])
    result["shards"] = ci_shards.plan_shards(files, count, costs) if count else []
    return result


def _earlier_plan(repo: Path) -> dict | None:
    name = os.environ["GITHUB_REPOSITORY"]
    artifacts = ci_ledger.GitHubReports(repo, name).artifacts(int(os.environ["GITHUB_RUN_ID"]))
    if PLAN_ARTIFACT not in artifacts:
        return None
    return json.loads(testmon_record.artifact_file(repo, name, artifacts[PLAN_ARTIFACT], PLAN_FILE))


def plan_once(
    repo: Path, event: dict, attempt: int,
    earlier: Callable[[Path], dict | None] = _earlier_plan, sources: Sources | None = None,
) -> tuple[dict, bool]:
    """This run's plan: a later attempt reuses the one an earlier attempt wrote."""
    if attempt > 1 and (written := earlier(repo)) is not None:
        return written, True
    return plan(repo, event, sources), False


def publish(repo: Path, chosen: dict, reused: bool) -> None:
    directory = repo / PLAN_ARTIFACT
    directory.mkdir(exist_ok=True)
    (directory / PLAN_FILE).write_text(json.dumps(chosen, indent=1, sort_keys=True))
    count = len(chosen["shards"])
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"reused={str(reused).lower()}", file=output)
        print(f"count={count}", file=output)
        print(f"full={str(chosen['selection'] == affected_tests.ALL).lower()}", file=output)
        print(f"matrix={json.dumps(list(range(count)))}", file=output)
        print(f"shards={json.dumps(chosen['shards'])}", file=output)
    print("\n".join(selection_lines(chosen)))


def selection_lines(chosen: dict) -> list[str]:
    lines = [f"Base: {chosen['base']}", f"Head: {chosen['head']}"]
    if chosen["release"]:
        return [*lines, "Release PR: nothing is owed here; it waits for the complete run "
                        "at its base."]
    selected = len({file for shard in chosen["shards"] for file in shard})
    if chosen["selection"] == affected_tests.ALL:
        lines.append(f"Selection: ALL ({chosen['cause']})")
    lines.append(f"Test files selected: {selected} of {chosen['suite_files']}")
    if chosen["night"]:
        lines.append(f"Tests of tools this change leaves alone, run in the night: "
                     f"{len(chosen['night'])} files")
    if chosen["suite_seconds"]:
        share = 100 * chosen["selected_seconds"] / chosen["suite_seconds"]
        lines.append(f"Recorded seconds selected: {chosen['selected_seconds']:.0f} of "
                     f"{chosen['suite_seconds']:.0f} ({share:.1f}%)")
        if chosen["unrecorded"]:
            lines.append(f"Files without a recorded duration, counted at the mean: "
                         f"{len(chosen['unrecorded'])}")
    else:
        lines.append(f"Recorded seconds: unavailable ({chosen['durations']}); "
                     "split by file count")
    return [*lines, f"Shards: {len(chosen['shards'])}"]


def _shard_reports(reports: Path, shards: list[list[str]], attempt: int) -> dict[int, Path]:
    """Check every report against the plan; return each shard's latest report."""
    latest: dict[int, tuple[int, Path]] = {}
    for path in sorted(reports.iterdir()) if reports.is_dir() else ():
        parsed = ci_ledger.shard_attempt(path.name)
        if parsed is None or parsed[1] > attempt:
            continue
        index, number = parsed
        if index >= len(shards):
            raise ValueError(f"report {path.name} is for a shard the plan does not have")
        inventory = json.loads((path / ci_ledger.INVENTORY).read_text())
        if sorted(inventory["planned"]) != sorted(shards[index]):
            raise ValueError(f"report {path.name} does not list the files planned for it")
        if index not in latest or number > latest[index][0]:
            latest[index] = number, path
    return {index: path for index, (_, path) in latest.items()}


def _outcome_lines(latest: dict[int, Path]) -> list[str]:
    skipped, deselected = 0, set()
    by_file: dict[str, set[str]] = {}
    for path in latest.values():
        files = {file.name: file.read_bytes() for file in path.iterdir()
                 if file.suffix == ".xml" or file.name == ci_ledger.INVENTORY}
        cases, fully = ci_ledger.inventoried_cases(files)
        deselected.update(fully)
        for case in cases:
            skipped += case.outcome == "skipped"
            by_file.setdefault(case.node.partition("::")[0], set()).add(case.outcome)
    every = sorted(file for file, outcomes in by_file.items() if outcomes == {"skipped"})
    return [
        f"Skipped tests: {skipped}",
        f"Files whose every test skipped: {len(every)}",
        *(f"- every test skipped: {file}" for file in every),
        f"Fully deselected files: {len(deselected)}",
        *(f"- fully deselected: {file}" for file in sorted(deselected)),
    ]


def judge(repo: Path, needs: dict, attempt: int) -> tuple[bool, list[str]]:
    """The `acceptance` verdict and its report; missing evidence is unavailable."""
    lines = ["### Affected acceptance"]

    def unavailable(cause: str) -> tuple[bool, list[str]]:
        return False, [*lines, "Verdict: unavailable", f"Cause: {cause}"]

    if needs.get(PLAN_JOB, {}).get("result") != "success":
        return unavailable("the plan job did not succeed")
    try:
        chosen = json.loads((repo / PLAN_ARTIFACT / PLAN_FILE).read_text())
        lines.extend(selection_lines(chosen))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return unavailable(f"the plan is unreadable: {exc}")
    shards = chosen["shards"]
    result = needs.get(SHARD_JOB, {}).get("result")
    if not shards:
        if result != "skipped":
            return unavailable(f"the shard job was {result} for a plan with no shards")
        return True, [*lines, "Verdict: green", *(
            () if chosen["release"] else ("Nothing selected: no test is owed here.",)
        )]
    if result not in ("success", "failure"):
        return unavailable(f"the shard job was {result}")
    reports = repo / REPORTS
    try:
        latest = _shard_reports(reports, shards, attempt)
        attempts = ci_ledger.downloaded_attempts(
            reports, attempt, sharded=True, count=len(shards),
        )
        entries = ci_ledger.parse_ledger((repo / ci_ledger.LEDGER).read_text())
        lines.extend(_outcome_lines(latest))
    except ci_ledger.EVIDENCE_ERRORS as exc:
        return unavailable(str(exc))
    verdict = ci_ledger.compare_attempts(attempts, entries, lambda _: True)
    shard_of = {file: index for index, files in enumerate(shards) for file in files}

    def label(node: str) -> str:
        text = f" (shard {shard_of.get(node.partition('::')[0], '?')})"
        signatures = {sig for report in attempts for sig in report.failed.get(node, ())}
        entry = entries.get(node)
        if entry is not None and not signatures <= entry.signatures:
            text += " — its ledger entry has a different signature"
        return text

    return not verdict.red, [*lines, *ci_ledger.verdict_lines(verdict, label)]


def cli(args: list[str]) -> int:
    repo = Path.cwd()
    command, *values = args
    if command == "plan":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        chosen, reused = plan_once(repo, event, int(os.environ["GITHUB_RUN_ATTEMPT"]))
        publish(repo, chosen, reused)
        return 0
    if command == "shard":
        index = int(values[0])
        return ci_shards.run_affected_shard(index, json.loads(os.environ["SHARDS"])[index])
    raise ValueError(f"Unexpected affected command: {command}")


def verify() -> bool:
    green, lines = judge(
        Path.cwd(), json.loads(os.environ["NEEDS"]), int(os.environ["GITHUB_RUN_ATTEMPT"]),
    )
    ci_plan._write_run_report(lines)
    return green
