"""Hosted CI selection and fail-closed result join (not a backend test selector)."""

from __future__ import annotations

import ast
import functools
import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote

from scripts import affected_tests, ci_ledger, ci_ory, ci_turn, testmon_record

# What holds the Instagram bridge to the platform contract; the `go` job runs it.
_BRIDGE_SUITE = ("tests/fixtures/instagram_bridge/", "tests/web/api_conformance.py",
                 "tests/instagram_world.py", "tests/integration/test_instagram_bridge_conforms.py")
JOBS = (
    "python",
    "contracts",
    "graph-reader-pins",
    "ory",
    "ory-journey",
    "browser",
    "portal-static",
    "whatsapp-bridge",
    "go",
    "aws",
    "dependency-review",
    "codeql-python",
    "codeql-javascript",
    "codeql-go",
    "codeql-actions",
)

_PYTHON_DEPS = {"pyproject.toml", "uv.lock"}
# What each real-service job runs, beyond its own tests. A pull request starts the job
# only for these; a master push of code starts them, but for `ory-journey`.
_ORY_PATHS = (
    "deploy/ory/", "nora/infra/ory/", "nora/people/", "nora/domain/", "nora/web/",
    "nora/infra/sql/otp.py", "nora/persons.py", "nora/platform/signal/consent.py",
    "nora/policy.py", "scripts/check_ory_", "tests/integration/test_managed_",
)
_BROWSER_PATHS = (
    "nora/infra/computer/", "nora/agent/web_browse", "nora/app/computer_",
    "nora/domain/computer.py", "nora/policy.py",
    "tests/integration/test_web_browse_journey.py", "tests/unit/test_web_browse_tool.py",
)
_GRAPH_READER_PATHS = (
    "nora/", "evals/", "scripts/", "tests/architecture/graph_", "tests/architecture/test_graph_",
)
# What a component's own build or tests read outside its folder.
_READ_BY = {
    "portal-static": (
        "deploy/portal/", "nora/documents/", ".release-please-manifest.json",
        "tests/fixtures/group_music.json", "assets/nora-emblem.svg",
        "assets/nora-emblem-small.svg", "nora/agent/catalog/entries/__init__.py",
    ),
    # Its step over the web app's sample: contrast and accessible names.
    "browser": ("portal/",),
    "ory": ("deploy/postgres/",),
    "aws": (
        "deploy/ory/", "deploy/postgres/", "deploy/portal/Dockerfile", "deploy/portal/Caddyfile",
        "config.example.toml",
    ),
}
# No component job builds or tests these. The backend tests that open one still run: Affected
# selects them by the record. A path that is in no list starts every job.
_NO_COMPONENT = (
    "deploy/", "assets/", "voice-lab/", ".githooks/", ".github/ISSUE_TEMPLATE/",
    "docker-compose.yml", "Dockerfile", ".dockerignore", ".gitignore", ".env.example",
    "config.example.toml", "identity.example.toml", "policy.example.toml", "secret.example.toml",
    "release-please-config.json", ".release-please-manifest.json",
)
# The scanners read the whole repository, so they go by the kind of file, wherever it is.
_JAVASCRIPT = frozenset({".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".mdx"})
_ACTIONS_ONLY = (".github/workflows/", ".github/dependabot.yml")
_EVERY_JOB = (".github/workflows/ci.yml", "scripts/ci_plan.py", "scripts/ci_ory.py")
COMPLETE_JOBS = ("complete-plan", "complete-shard")


def classify(
    paths: list[str], repo: Path = affected_tests.ROOT,
) -> dict[str, bool]:
    plan = dict.fromkeys(JOBS, False)
    plan["contracts"] = True
    for path in paths:
        source, locked = Path(path).suffix != ".md", path in _PYTHON_DEPS
        if locked or (source and path.startswith(_ORY_PATHS)) or ci_ory.needs_ory(path):
            plan["ory"] = True
        if locked or (source and path.startswith(_BROWSER_PATHS)):
            plan["browser"] = True
        if source and path.startswith(_GRAPH_READER_PATHS):
            plan["graph-reader-pins"] = True
        # These component contracts read shared generated schemas/fixtures.
        if path.startswith("nora/documents/"):
            plan["codeql-javascript"] = True
        if path.startswith(_BRIDGE_SUITE):
            plan["go"] = plan["codeql-go"] = True
        name = Path(path).name
        suffix = Path(path).suffix
        if path in _EVERY_JOB:
            plan = dict.fromkeys(JOBS, True)
            break
        for job, read in _READ_BY.items():
            if source and path.startswith(read):
                plan[job] = True
        dependency = name in {
            *_PYTHON_DEPS,
            "package.json",
            "package-lock.json",
            "go.mod",
            "go.sum",
        } or (name.startswith("requirements") and suffix == ".txt")
        # GitHub reads a workflow as a manifest of the actions it uses.
        if dependency or path.startswith(".github/workflows/"):
            plan["dependency-review"] = True
        if suffix == ".py":
            plan["codeql-python"] = True
        if suffix in _JAVASCRIPT:
            plan["codeql-javascript"] = True
        if path.startswith("portal/"):
            if suffix != ".md" or dependency:
                plan["portal-static"] = True
                if dependency or name.endswith("config.json"):
                    plan["codeql-javascript"] = True
        elif source and path.startswith(("deploy/instagram-bridge/", "deploy/http-egress/")):
            plan["go"] = plan["codeql-go"] = True
        elif path.startswith("deploy/aws/") and suffix != ".md":
            plan["aws"] = True
        elif source and path.startswith(("deploy/whatsapp-bridge/", "deploy/voice-sidecar/")):
            plan["whatsapp-bridge"] = plan["codeql-javascript"] = True
        elif affected_tests._is_doc_or_data(path, repo):
            continue
        elif path.startswith(_ACTIONS_ONLY):
            plan["codeql-actions"] = True
        elif path.startswith(_NO_COMPONENT):
            continue
        elif path.startswith((
            "nora/", "evals/", "tests/", "scripts/", "plugins/", "Makefile",
        )) or path in _PYTHON_DEPS:
            plan["python"] = True
            if dependency:
                plan["codeql-python"] = True
        else:  # The build and analyzer policy under `.github/`, and what no list knows.
            plan = dict.fromkeys(JOBS, True)
            break
    # The Ory gate is split in two for wall-clock headroom; both halves share
    # one selection so the join holds each on exactly the same diffs.
    plan["ory-journey"] = plan["ory"]
    return plan


RELEASE_HEAD_REF = "release-please--branches--master--components--nora"

# Only release metadata changes qualify for the release bypass.
_RELEASE_FILES = frozenset({
    ".release-please-manifest.json", "CHANGELOG.md",
    "nora/__init__.py", "pyproject.toml", "uv.lock",
})


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed git argv, repo-local
        ["git", *args], cwd=repo, capture_output=True, text=True,  # noqa: S607
        check=True,
    ).stdout


def _init_version_only(old: str, new: str) -> bool:
    """Identical ASTs except the module-level `__version__` constant — a
    function-local `__version__` edit changes the tree and is not a release."""
    try:
        ot, nt = ast.parse(old), ast.parse(new)
    except SyntaxError:
        return False
    def scrub(tree):
        hits = 0
        for node in tree.body:
            targets = (
                node.targets if isinstance(node, ast.Assign)
                else [node.target] if isinstance(node, ast.AnnAssign) else []
            )
            if any(isinstance(t, ast.Name) and t.id == "__version__" for t in targets):
                node.value = ast.Constant("__release__")
                hits += 1
        return hits
    return scrub(ot) == 1 and scrub(nt) == 1 and ast.dump(ot) == ast.dump(nt)


def _version_only(path: str, old: str, new: str) -> bool:
    """Identical TOML except the project's own version, which must differ."""
    try:
        o, n = tomllib.loads(old), tomllib.loads(new)
    except tomllib.TOMLDecodeError:
        return False
    ov = testmon_record.scrub_version(path, o)
    nv = testmon_record.scrub_version(path, n)
    return ov is not None and nv is not None and ov != nv and o == n


def _manifest_version_only(old: str, new: str) -> bool:
    """Identical JSON object except the nora component version (`.`)."""
    try:
        o, n = json.loads(old), json.loads(new)
    except ValueError:
        return False
    if not isinstance(o, dict) or not isinstance(n, dict) or set(o) != set(n):
        return False
    if not isinstance(o.get("."), str) or not isinstance(n.get("."), str):
        return False
    if o["."] == n["."]:
        return False
    return all(k == "." or o[k] == n[k] for k in o)


# A strict release file changes one ASCII version line and its parsed field.
_STRICT_LINE = {
    "nora/__init__.py": rb'^__version__ = "\d+\.\d+\.\d+"$',
    "pyproject.toml": rb'^version = "\d+\.\d+\.\d+"$',
    "uv.lock": rb'^version = "\d+\.\d+\.\d+"$',
    ".release-please-manifest.json": rb'^\s+"\.": "\d+\.\d+\.\d+"$',
}


def _git_bytes(repo: Path, *args: str) -> bytes:
    return subprocess.run(  # noqa: S603 - fixed git argv, repo-local
        ["git", *args], cwd=repo, capture_output=True, check=True,  # noqa: S607
    ).stdout


def _one_line_bump(repo: Path, range_: str, path: str) -> bool:
    """The strict shape, read as BYTES: ASCII only, exactly one removed and
    one added line, both matching the file's full-line version pattern and
    differing. A second hunk, CRLF, BOM or any non-ASCII byte is ineligible."""
    patch = _git_bytes(repo, "diff", "-U0", range_, "--", path)
    try:
        text = patch.decode("ascii")
    except UnicodeDecodeError:
        return False
    # split on \n only: splitlines() would eat the \r of a CRLF line and let
    # it pass the pattern; the trailing \r must fail it instead
    added = [line[1:] for line in text.split("\n")
             if line.startswith("+") and not line.startswith("+++")]
    removed = [line[1:] for line in text.split("\n")
               if line.startswith("-") and not line.startswith("---")]
    if len(added) != 1 or len(removed) != 1 or added == removed:
        return False
    pattern = re.compile(_STRICT_LINE[path])
    return bool(
        pattern.match(added[0].encode()) and pattern.match(removed[0].encode())
    )


def _additions_only(repo: Path, range_: str, path: str) -> bool:
    """CHANGELOG.md keeps free text but pure additions: no removed lines."""
    patch = _git(repo, "diff", "-U0", range_, "--", path)
    added = [line for line in patch.split("\n")
             if line.startswith("+") and not line.startswith("+++")]
    removed = [line for line in patch.split("\n")
               if line.startswith("-") and not line.startswith("---")]
    return bool(added) and not removed


def _release_semantic(repo: Path, range_: str, path: str, old: str, new: str) -> bool:
    if path == "CHANGELOG.md":
        return _additions_only(repo, range_, path)
    if not _one_line_bump(repo, range_, path):
        return False
    if path == "nora/__init__.py":
        return _init_version_only(old, new)
    if path in ("pyproject.toml", "uv.lock"):
        return _version_only(path, old, new)
    return _manifest_version_only(old, new)


def _diff_entries(repo: Path, range_: str) -> list[tuple[str, str, str, str]]:
    """(path, src_mode, dst_mode, status) per `git diff --raw` line."""
    entries = []
    for line in _git(repo, "diff", "--raw", range_).splitlines():
        meta, _, path = line.partition("\t")
        fields = meta.lstrip(":").split()
        entries.append((path, fields[0], fields[1], fields[4]))
    return entries


def release_eligible(repo: Path, event: dict) -> bool:
    """The release bypass: same-repository release branch AND a diff that
    release-please could have written — release files only, modifications
    only (a delete, rename or mode change is not), and inside each strict
    file only its release field, checked semantically (AST/TOML/JSON), not
    by line spelling. Anything else — a fork, a borrowed branch name, a
    runtime or content change — runs the normal selected acceptance."""
    pr = event.get("pull_request") or {}
    head, base = pr.get("head") or {}, pr.get("base") or {}
    if head.get("ref") != RELEASE_HEAD_REF:
        return False
    if (head.get("repo") or {}).get("full_name") != os.environ.get(
        "GITHUB_REPOSITORY"
    ):
        return False
    return _release_diff(repo, base.get("sha", ""), head.get("sha", ""))


def _release_diff(repo: Path, base: str, head: str) -> bool:
    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, head)):
        return False
    try:
        range_ = f"{base}...{head}"
        entries = _diff_entries(repo, range_)
        if not entries or any(
            status != "M" or src_mode != "100644" or dst_mode != "100644"
            for _, src_mode, dst_mode, status in entries
        ):
            return False
        if any(path not in _RELEASE_FILES for path, *_ in entries):
            return False
        for path, *_ in entries:
            old = _git(repo, "show", f"{base}:{path}")
            new = _git(repo, "show", f"{head}:{path}")
            if not _release_semantic(repo, range_, path, old, new):
                return False
    except Exception:  # noqa: BLE001 - an unreadable diff is never eligible
        return False
    return True


def complete_on_push(
    repo: Path, event: dict, paths: list[str], *, docs_only: bool,
) -> bool:
    return bool(paths) and not docs_only and not _release_diff(
        repo, event["before"], event["after"],
    )


def base_run_verdict(runs: dict[str, dict]) -> str:
    """Both push runs must pass, with executed complete acceptance."""
    automatic, complete = (runs.get(workflow, {}) for workflow in ci_ledger.WORKFLOWS)
    if any(
        run.get("status") == "completed" and run.get("conclusion") != "success"
        for run in (automatic, complete)
    ):
        return "failure"
    if any(run.get("status") != "completed" for run in (automatic, complete)):
        return "pending"
    return "success" if complete.get("shards_requested") is True else "failure"


def _base_run(repo: Path, sha: str) -> dict[str, dict]:
    reports = ci_ledger.GitHubReports(repo, testmon_record._repo_name(repo))
    return reports.base_push_runs(sha)


def _release_verdict(repo: Path, source: str) -> int:
    """One look, made again whenever a master run of CI or Complete ends."""
    history = _git(repo, "rev-list", "--first-parent", "--end-of-options", source, "--")
    newest_ci: dict = {}
    for sha in history.splitlines():
        runs = _base_run(repo, sha)
        if sha == source:
            newest_ci = runs.get(ci_ledger.CI_WORKFLOW, {})
        elif newest_ci and runs.get(ci_ledger.CI_WORKFLOW, {}).get("conclusion") == "cancelled":
            runs[ci_ledger.CI_WORKFLOW] = newest_ci  # It, or its parent, ran every job on this.
        complete = runs.get(ci_ledger.COMPLETE_WORKFLOW, {})
        state = complete.get("state", "undecided")
        verdict = base_run_verdict(runs) if state == "executed" else {
            "intentional skip": "skipped", "failure": "failure", "undecided": "pending",
        }[state]
        if verdict == "pending" and len(runs) == 1 and all(
            run.get("status") == "completed" for run in runs.values()
        ):
            verdict = "failure"  # One push starts both. The other was never made, so none will end.
        automatic = runs.get(ci_ledger.CI_WORKFLOW, {})
        print(
            f"release verdict on {sha}: CI={automatic.get('id')} Complete={complete.get('id')} "
            f"(CI {automatic.get('conclusion')}, Complete {complete.get('conclusion')}) "
            f"state={state} verdict={verdict}",
            flush=True,
        )
        if state != "intentional skip":
            break
    else:
        print(f"release verdict on {source}: no executed Complete push run", file=sys.stderr)
        return 1
    if verdict == "failure" and ci_turn.carried_by_a_newer_push(repo, source, complete):
        print(f"release verdict on {source}: a newer push carries the release")
        return ci_turn.LATER
    if verdict == "failure" and any(
        run.get("conclusion") in ("failure", "timed_out", "startup_failure")
        for run in (automatic, complete)
    ):
        return ci_turn.BLOCKED
    return {"success": 0, "pending": ci_turn.LATER}.get(verdict, 1)


def _covered(selected, node_file: str) -> bool:
    return selected == affected_tests.ALL or any(
        node_file == target or node_file.startswith(target.rstrip("/") + "/")
        for target in selected
    )


def escape_lines(failed: list[str], selected) -> list[str]:
    """Each post-merge failure and whether the merged diff's selection ran it.

    A test red on master that the diff's selection skipped is an escape — the
    counter the design's reversal condition counts.
    """
    escapes = [node for node in failed if not _covered(selected, node.split("::", 1)[0])]
    lines = [
        "### Escape report",
        f"failed tests: {len(failed)}, escapes (red, not selected): {len(escapes)}",
    ]
    for node in failed:
        mark = "ESCAPED" if node in escapes else "selected"
        lines.append(f"- `{node}` — {mark}")
    return lines


def verify(plan: dict[str, bool], needs: dict, jobs: tuple[str, ...] = JOBS) -> bool:
    if set(plan) != set(jobs) or any(type(v) is not bool for v in plan.values()):
        return False
    if needs.get("classify", {}).get("result") != "success":
        return False
    return all(
        needs.get(job, {}).get("result") == ("success" if selected else "skipped")
        for job, selected in plan.items()
    )


def changed_paths(event: dict, repo: Path) -> list[str]:
    """Full local merge-base diff, no API cap; renames expose both paths."""
    if "pull_request" in event:
        base = event["pull_request"]["base"]["sha"]
        head = event["pull_request"]["head"]["sha"]
    else:
        base, head = event["before"], event["after"]
    # SHAs are argv values, never shell or git options.
    if any(len(ref) != 40 or any(c not in "0123456789abcdef" for c in ref) for ref in (base, head)):
        raise ValueError("Expected immutable commit SHAs")
    return affected_tests.git_changed_paths(repo, base, head=head)


def codeql_findings(event: dict, repo: Path, directory: Path) -> int:
    """Count high/critical or error findings on added PR lines, never raw code.

    Analysis still covers the full language. Baseline events upload existing
    findings without blocking on historical alerts; PRs gate newly changed lines.
    Malformed or absent SARIF raises so the scan cannot silently pass.
    """
    files = list(directory.glob("*.sarif"))
    if not files:
        raise ValueError("CodeQL produced no SARIF")
    changed: dict[str, set[int]] = {}
    if "pull_request" in event:
        # CodeQL analyzes the event's merge checkout, so its locations must
        # match that tree rather than the PR head's pre-merge line numbers.
        parents = subprocess.check_output(
            ["git", "rev-list", "--parents", "-n", "1", "HEAD"],  # noqa: S607
            cwd=repo, text=True,
        ).split()
        if len(parents) != 3 or parents[2] != event["pull_request"].get("head", {}).get("sha"):
            raise ValueError("Expected the analyzed PR merge checkout")
        paths = subprocess.check_output(
            ["git", "diff", "--name-only", "--no-renames", "-z", "HEAD^1", "HEAD"],  # noqa: S607
            cwd=repo,
        )
        for raw_path in paths.split(b"\0"):
            if not raw_path:
                continue
            path = raw_path.decode("utf-8")
            diff = subprocess.check_output(  # noqa: S603 -- fixed refs, paths after --
                ["git", "diff", "--no-ext-diff", "--unified=0", "HEAD^1", "HEAD", "--", path],  # noqa: S607
                cwd=repo, text=True,
            )
            lines: set[int] = set()
            for start, length in re.findall(r"^@@ .* \+(\d+)(?:,(\d+))? @@", diff, re.MULTILINE):
                lines.update(range(int(start), int(start) + (int(length) if length else 1)))
            changed[path] = lines
    blocked = 0
    for file in files:
        runs = json.loads(file.read_text())["runs"]
        if not runs:
            raise ValueError("CodeQL SARIF contains no analysis runs")
        for run in runs:
            if any(i.get("executionSuccessful") is False for i in run.get("invocations", [])):
                raise ValueError("CodeQL reported an unsuccessful analysis")
            components = [run["tool"]["driver"], *run["tool"].get("extensions", [])]
            rules = {r["id"]: r for component in components for r in component.get("rules", [])}
            for result in run["results"]:
                rule = rules[result["ruleId"]]
                severity = float(rule.get("properties", {}).get("security-severity", 0))
                level = result.get("level", rule.get("defaultConfiguration", {}).get("level"))
                if severity < 7 and level != "error":
                    continue
                for location in result["locations"]:
                    physical = location["physicalLocation"]
                    path = unquote(physical["artifactLocation"]["uri"])
                    region = physical["region"]
                    if changed.get(path, set()).intersection(
                        range(region["startLine"], region.get("endLine", region["startLine"]) + 1),
                    ):
                        blocked += 1
                        break
    return blocked


def _ledger_at(repo: Path, sha: str) -> dict[str, ci_ledger.Entry]:
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("expected an immutable ledger commit SHA")
    if not _git(repo, "ls-tree", sha, "--", ci_ledger.LEDGER):
        return {}
    return ci_ledger.parse_ledger(_git(repo, "show", f"{sha}:{ci_ledger.LEDGER}"))


def _check_ledger(repo: Path, base: str) -> int:
    previous = _ledger_at(repo, base)
    proposed = ci_ledger.parse_ledger((repo / ci_ledger.LEDGER).read_text())
    paths = _git(repo, "diff", "--name-only", "--no-renames", "-z", base, "HEAD").split("\0")
    reports = ci_ledger.GitHubReports(repo, os.environ["GITHUB_REPOSITORY"])
    errors = ci_ledger.check_ledger(
        previous, proposed, filter(None, paths), datetime.now(UTC).date(), reports.failed_on_master,
    )
    for error in errors:
        print(f"known-red ledger: {error}")
    return int(bool(errors))


def _change_reached(repo: Path) -> tuple[list[str] | str, str | None]:
    """What the change under this run selects, as `ci_affected.selection_before` answers."""
    from scripts import ci_affected

    event_name = os.environ.get("GITHUB_EVENT_NAME")
    if event_name == "schedule":
        return affected_tests.ALL, "a scheduled run has no change"
    if event_name == "push":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        base = ci_turn.tested_before(repo, event["before"])
        paths = changed_paths({"before": base, "after": event["after"]}, repo)
    else:
        base = ("HEAD^1" if os.environ["GITHUB_REF"] == "refs/heads/master"
                else _git(repo, "merge-base", "origin/master", "HEAD").strip())
        paths = affected_tests.git_changed_paths(repo, base)
    return ci_affected.selection_before(repo, paths, base)


def _escape_report(
    attempts: list[ci_ledger.Results],
    selection: Callable[[], tuple[list[str] | str, str | None]],
) -> list[str]:
    failed = sorted({node for report in attempts for node in report.failed})
    if not failed:
        return []
    try:
        selected, cause = selection()
    except Exception as exc:  # noqa: BLE001 - never report a made-up selection
        selected, cause = affected_tests.ALL, f"{type(exc).__name__}: {exc}"
    if cause:
        return ["### Escape report", f"unavailable: the change's selection is unknown ({cause})"]
    return escape_lines(failed, selected)


def _write_run_report(lines: list[str]) -> None:
    report = "\n".join(lines)
    print(report)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a") as output:
            print(report, file=output)


def _candidate_lines(
    repo: Path, attempts: list[ci_ledger.Results], entries: dict[str, ci_ledger.Entry],
) -> list[str]:
    today = datetime.now(UTC).date()
    reports = ci_ledger.GitHubReports(repo, os.environ["GITHUB_REPOSITORY"])
    current = int(os.environ["GITHUB_RUN_ID"])
    history = reports.candidate_history(
        today, current, attempts, entries, lambda sha: _ledger_at(repo, sha),
    )
    flaky, removals = ci_ledger.candidates(history, entries, today)
    return [
        f"Flaky-entry candidates: {len(flaky)}",
        *(f"- flaky candidate: {node!r}" for node in flaky),
        f"Removal candidates: {len(removals)}",
        *(f"- remove candidate: {node!r}" for node in removals),
    ]


def _verify_complete(
    repo: Path, plan: dict[str, bool], needs: dict, jobs: tuple[str, ...], *, sharded: bool,
) -> bool:
    backend = needs.get("complete-shard" if sharded else "ory", {})
    if backend.get("result") != "success":
        _write_run_report([
            "### Backend ledger", "Unavailable: backend job had an infrastructure failure.",
        ])
        return False
    attempt = int(os.environ["GITHUB_RUN_ATTEMPT"] if sharded
                  else backend.get("outputs", {})["acceptance_attempt"])
    entries = ci_ledger.parse_ledger((repo / ci_ledger.LEDGER).read_text())
    attempts = ci_ledger.downloaded_attempts(repo / "backend-reports", attempt, sharded=sharded)
    selection = functools.cache(lambda: _change_reached(repo))
    verdict = ci_ledger.compare_attempts(
        attempts, entries, lambda node: _covered(selection()[0], node.split("::", 1)[0]),
    )
    lines = ci_ledger.verdict_lines(verdict)
    if sharded and verdict.noise:
        (repo / ci_ledger.NOISE_FILE).write_text(json.dumps({"noise": sorted(verdict.noise)}))
    if sharded and os.environ["GITHUB_EVENT_NAME"] == "push":
        lines.extend(_escape_report(attempts, selection))
    # A minute of reading older runs, which a release does not wait for.
    elif sharded and os.environ["GITHUB_REF"] == "refs/heads/master":
        try:
            lines.extend(_candidate_lines(repo, attempts, entries))
        except _LEDGER_ERRORS as exc:
            lines.append(f"Candidate history unavailable: {exc}")
    _write_run_report(lines)
    return not verdict.red and verify(plan, needs, jobs)


_LEDGER_ERRORS = ci_ledger.EVIDENCE_ERRORS


def _complete_cli(args: list[str]) -> int:
    from scripts import ci_shards

    repo = Path.cwd()
    command, *values = args
    if command == "plan":
        ci_shards.latest_durations(repo)
        ci_shards.publish_plan(repo)
    elif command == "shard":
        return ci_shards.run_shard(int(values[0]))
    elif command == "merge":
        ci_shards.merge_run(Path(values[0]), repo)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
            print(f"name={testmon_record.artifact_name(repo)}", file=output)
            print(f"fixtures={testmon_record.fixture_artifact_name(repo)}", file=output)
    elif command == "summary":
        ci_shards.summarize(values[0])
        _write_run_report(ci_shards.costliest_files(repo))
    else:
        raise ValueError(f"Unexpected complete command: {command}")
    return 0


def _verify_workflow(repo: Path, workflow: str) -> bool:
    needs = json.loads(os.environ["NEEDS"])
    event = os.environ.get("GITHUB_EVENT_NAME")
    if workflow == "complete":
        push = os.environ["COMPLETE_PUSH"]
        if event == "push" and push == "false":
            return verify(dict.fromkeys(COMPLETE_JOBS, False), needs, COMPLETE_JOBS)
        if event not in ci_ledger.MASTER_EVENTS or (event == "push" and push != "true"):
            return False
        return _verify_complete(
            repo, dict.fromkeys(COMPLETE_JOBS, True), needs, COMPLETE_JOBS, sharded=True,
        )
    if workflow == "affected":
        from scripts import ci_affected

        return ci_affected.verify()
    if workflow != "automatic":
        raise ValueError(f"Unexpected verify workflow: {workflow}")
    plan = json.loads(os.environ["PLAN"])
    if event == "workflow_dispatch":
        return _verify_complete(repo, plan, needs, JOBS, sharded=False)
    return verify(plan, needs, JOBS)


def _needs_full_run(repo: Path, before: str, after: str) -> bool:
    event = {"before": before, "after": after}
    paths = changed_paths(event, repo)
    docs_only = all(affected_tests._is_doc_or_data(path, repo) for path in paths)
    return complete_on_push(repo, event, paths, docs_only=docs_only)


def _classify_complete(repo: Path, event: dict) -> int:
    complete_push = False
    if os.environ["GITHUB_EVENT_NAME"] == "push":
        complete_push = _needs_full_run(repo, event["before"], event["after"])
        print(f"before={event['before']} after={event['after']} "
              f"complete_push={str(complete_push).lower()}")
        # A run started again by hand is wanted, whatever master did since.
        if complete_push and os.environ.get("GITHUB_RUN_ATTEMPT") == "1" and not ci_turn.take(
            repo, event["after"], int(os.environ["GITHUB_RUN_ID"]),
            functools.partial(_needs_full_run, repo),
        ):
            return 1
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"complete_push={str(complete_push).lower()}", file=output)
    return 0


def main() -> int:
    if sys.argv[1:2] == ["complete"]:
        return _complete_cli(sys.argv[2:])
    if sys.argv[1:2] == ["affected"]:
        from scripts import ci_affected

        return ci_affected.cli(sys.argv[2:])
    if sys.argv[1:2] == ["named"]:
        from scripts import ci_named

        command, plan, output = sys.argv[2:]
        try:
            return ci_named.cli(command, Path(plan), Path(output))
        except _LEDGER_ERRORS as exc:
            print(f"Named CI unavailable: {exc}", file=sys.stderr)
            return 1
    repo = Path.cwd()
    if len(sys.argv) == 3 and sys.argv[1] == "release-verdict":
        try:
            return _release_verdict(repo, sys.argv[2])
        except _LEDGER_ERRORS as exc:
            print(f"release verdict on {sys.argv[2]} unavailable: {exc}", file=sys.stderr)
            return 1
    if sys.argv[1:2] == ["verify"] and len(sys.argv) == 3:
        try:
            return 0 if _verify_workflow(repo, sys.argv[2]) else 1
        except _LEDGER_ERRORS as exc:
            _write_run_report(["### Backend ledger", f"Unavailable: {exc}"])
            return 1
    if len(sys.argv) == 4 and sys.argv[1:3] == ["ledger", "--base"]:
        try:
            return _check_ledger(repo, sys.argv[3])
        except _LEDGER_ERRORS as exc:
            print(f"known-red ledger unavailable: {exc}")
            return 1
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    if sys.argv[1:] == ["classify-complete"]:
        return _classify_complete(repo, event)
    if sys.argv[1:] == ["codeql"]:
        blocked = codeql_findings(event, repo, repo / ".codeql-results")
        print(f"CodeQL findings above threshold on added PR lines: {blocked}")
        return 1 if blocked else 0
    paths: list[str] = []
    docs: list[str] = []
    eligible = version_only = False
    is_pr = "pull_request" in event
    event_name = os.environ.get("GITHUB_EVENT_NAME")
    try:
        paths = changed_paths(event, repo) if (
            is_pr or ("before" in event and "after" in event)) else []
        if event_name == "schedule":
            plan = {job: job.startswith("codeql-") for job in JOBS}
        else:
            plan = classify(paths, repo) if is_pr else dict.fromkeys(JOBS, True)
        docs = [p for p in paths if affected_tests._is_doc_or_data(p, repo)]
        testmon = is_pr and any(affected_tests.needs_record(p) for p in paths)
        # Manual dispatch runs complete acceptance and records dependencies.
        targets = affected_tests.select(paths, repo, testmon=False) if is_pr else "ALL"
        eligible = is_pr and release_eligible(repo, event)
        # CI and Complete passed on the code under this version, or the merge waits for them.
        if version_only := eligible and ci_turn.holds(functools.partial(
            _release_verdict, repo, event["pull_request"]["base"]["sha"],
        ), event["pull_request"].get("body")):
            plan = {**dict.fromkeys(JOBS, False), "contracts": True}
        elif "after" in event:
            plan["ory-journey"] = False  # Complete runs the same files on every push of code.
            # The release's own commit: its code is the parent's, which passed or it was not merged.
            if version_only := _release_diff(repo, event["before"], event["after"]) and (
                ci_turn.holds(functools.partial(_release_verdict, repo, event["before"]))):
                plan = {**dict.fromkeys(JOBS, False), "contracts": True}
        error = ""
    except Exception as exc:  # noqa: BLE001 -- every selector failure broadens and fails CI
        plan, targets, testmon, error = dict.fromkeys(JOBS, True), "ALL", True, str(exc)
    if not is_pr:
        plan["graph-reader-pins"] = False
    docs_only = bool(paths) and len(docs) == len(paths)
    # Python CodeQL stays outside PR and push budgets; schedule and dispatch run it.
    if event_name not in ("workflow_dispatch", "schedule"):
        plan["codeql-python"] = False
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print("plan=" + json.dumps(plan), file=output)
        print("readers=" + json.dumps(targets), file=output)
        print("docs_only=" + str(docs_only).lower(), file=output)
        text_only = not error and (
            version_only or (is_pr and affected_tests.text_only(paths, repo)))
        print("text_only=" + str(text_only).lower(), file=output)
        print("testmon=" + str(testmon).lower(), file=output)
        print("release_eligible=" + str(eligible).lower(), file=output)
        print("selection_error=" + json.dumps(error), file=output)
    # Broad work still runs; the final join must reject this error.
    return 1 if error else 0


if __name__ == "__main__":
    sys.exit(main())
