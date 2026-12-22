"""Validate live contribution metadata using trusted default-branch code only.

PR text is required-check input, never executable code. Issue feedback and local
spelling/style suggestions are advisory. No model or language service is called.
"""

from __future__ import annotations

import base64
import html
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from scripts.check_commit_subject import SUBJECT_RE, TYPES_RE, check_message, check_subject

ROOT = Path(__file__).resolve().parents[1]
PR_HEADINGS = re.findall(
    r"^## (.+)$", (ROOT / ".github/pull_request_template.md").read_text(), re.M
)
FREEFORM = [
    "What",
    "Why the current shape blocks it",
    "Shape",
    "Decisions to record",
    "Not in this issue",
]
DESIGN = ["The gap", "What's specified (decided, not open)", "Not built", "Depends on / feeds"]
PUBLIC_ISSUES = {
    "bug": [
        "Description",
        "Steps to reproduce",
        "Expected behavior",
        "Actual behavior",
        "Version and environment",
    ],
    "enhancement": ["Problem", "Proposed solution"],
}
BRANCH_RE = re.compile(rf"(?:{TYPES_RE})/[a-z0-9]+(?:-[a-z0-9]+)*")
MARKER = "<!-- nora-contribution-feedback -->"
NEEDS_INFO = "needs-info"
PLACEHOLDER = re.compile(
    r"^(?:TODO|TBD|PENDING(?:_[A-Z]+)*|\.{3}|"
    r"<(?:what|why|how|describe|insert|fill|gate result|test result)\b[^>]*>)$",
    re.I,
)


def prose(text: str, *, include_code: bool = False) -> list[str]:
    """Ignore comments and fenced examples when interpreting headings/prompts."""
    text = re.sub(r"<!--.*?(?:-->|\Z)", "", text, flags=re.S)
    lines, fence = [], ""
    for line in text.splitlines():
        mark = re.match(r"^\s*(`{3,}|~{3,})", line)
        if mark:
            if not fence:
                fence = mark[1]
            elif mark[1][0] == fence[0] and len(mark[1]) >= len(fence):
                fence = ""
            continue
        if not fence:
            lines.append(line)
        elif include_code:
            # Keep code as content without promoting its headings to form fields.
            lines.append("    " + line)
    return lines


def sections(text: str, levels=(2,), *, include_code: bool = False) -> list[tuple[str, str]]:
    result = []
    heading, lines = None, []
    for line in prose(text, include_code=include_code):
        match = re.match(r"^(#{2,3})\s+(.+?)\s*#*\s*$", line)
        if match and len(match[1]) in levels:
            if heading is not None:
                result.append((heading, "\n".join(lines)))
            heading, lines = match[2], []
        else:
            lines.append(line)
    if heading is not None:
        result.append((heading, "\n".join(lines)))
    return result


def has_placeholders(text: str) -> bool:
    for line in prose(text):
        value = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?", "", line)
        if PLACEHOLDER.fullmatch(value.strip(" *_`~#>")):
            return True
        line = re.sub(r"`[^`]*`", "", line)
        if PLACEHOLDER.fullmatch(line.strip()) or re.search(
            r"<(?:what|why|how|describe|insert|fill|gate result|test result)\b[^>]*>", line, re.I
        ):
            return True
    return False


def substantive(text: str) -> bool:
    clean = " ".join(prose(text)).strip()
    return (
        sum(ch.isalnum() for ch in clean) >= 4
        and clean.lower() not in {"none", "n/a", "not applicable", "_no response_"}
        and not PLACEHOLDER.fullmatch(clean)
    )


# release-please swaps `pending` for `tagged` once it publishes the merged release PR; that
# label change re-runs this check, which must still recognise the PR as the release PR.
RELEASE_LABELS = frozenset({"autorelease: pending", "autorelease: tagged"})

# GitHub's "Update branch" merges and PR merges into a stacked base (default subject, or one
# given at merge time ending in the PR number). No local hook sees them; the merged PR's own
# commits were judged when it was open.
UPDATE_BRANCH_RE = re.compile(
    r"^Merge (branch '[^']+' into \S+|pull request #\d+ from \S+)$|^\S.* \(#\d+\)$"
)
MAX_COMMIT_ERRORS = 5


def commit_problems(commits: list[dict]) -> list[str]:
    """Subject and body rules for every commit a PR carries, judged by the same function
    the local commit-msg and pre-push hooks use, so a `--no-verify` commit is still seen."""
    errors = []
    for commit in commits:
        message = commit["commit"]["message"]
        subject = message.splitlines()[0] if message else ""
        if len(commit.get("parents", [])) > 1 and UPDATE_BRANCH_RE.match(subject):
            continue
        for problem in check_message(message):
            errors.append(f"Commit {commit['sha'][:7]}: {problem.splitlines()[0]}")
    if len(errors) > MAX_COMMIT_ERRORS:
        errors = [*errors[:MAX_COMMIT_ERRORS], f"...and {len(errors) - MAX_COMMIT_ERRORS} more."]
    return errors


def pr_problems(
    item: dict,
    repository: str,
    release_login: str = "",
    commits: list[dict] | None = None,
    requires_cross_vendor_review: bool = False,
    requirements: frozenset[str] = frozenset(),
) -> list[str]:
    title, body = item["title"].strip(), item.get("body") or ""
    errors = []
    if not SUBJECT_RE.fullmatch(title) or check_subject(title):
        errors.append("Use a declared Conventional Commit title, e.g. `docs: clarify setup`.")
    login = item["user"]["login"]
    owned_bot = (
        item["user"]["type"] == "Bot"
        and (item["head"].get("repo") or {}).get("full_name") == repository
    )
    release = (
        owned_bot
        and login in {"github-actions[bot]", release_login}
        and item["head"]["ref"].startswith("release-please--branches--master")
        and any(x["name"] in RELEASE_LABELS for x in item["labels"])
    )
    if release:
        if not (
            re.fullmatch(r"chore\(master\): release v?\d+\.\d+\.\d+(?:-[\w.-]+)?", title)
            and body.startswith(":robot: I have created a release")
            and re.search(r"^## \[v?\d+\.\d+\.\d+", body, re.M)
        ):
            errors.append(
                "The release PR must contain Release Please's generated title and changelog."
            )
        # Generated metadata must remain a single commit on its recorded source.
        # Strict branch rules then stop a master push racing the auto-merge.
        if commits is not None and item.get("state") != "closed":
            source = (item.get("base") or {}).get("sha", "")
            if not (
                len(commits) == 1
                and re.fullmatch(r"[0-9a-f]{40}", source)
                and commits[0]["sha"] == item["head"]["sha"]
                and [p["sha"] for p in commits[0].get("parents", [])] == [source]
                and commits[0]["commit"]["message"].splitlines()[0] == title
                and re.findall(r"^Release-Candidate: ([0-9a-f]{40})$", body, re.M) == [source]
            ):
                errors.append(
                    "Re-prepare release metadata from current master; never update its branch."
                )
        return errors
    if owned_bot and login == "dependabot[bot]" and item["head"]["ref"].startswith("dependabot/"):
        if not re.search(r"\b(?:Bumps|Updates)\s", body):
            errors.append(
                "The dependency PR must contain Dependabot's generated update description."
            )
        return errors
    if commits is not None:
        errors.extend(commit_problems(commits))
    if not BRANCH_RE.fullmatch(item["head"]["ref"]):
        errors.append(
            "Name the branch `<type>/<kebab-slug>` with a declared commit type, "
            "e.g. `fix/message-delivery` (CONTRIBUTING.md, Branch naming)."
        )
    found = sections(body)
    names = [name for name, _ in found]
    if len(set(names)) != len(names):
        errors.append("Remove duplicate PR sections.")
    if any(name not in PR_HEADINGS for name in names):
        errors.append("Use the PR template headings; `Summary` and `Test plan` are retired.")
    elif names != sorted(names, key=PR_HEADINGS.index):
        errors.append("Keep PR sections in the order shown in the template.")
    mapping = dict(found)
    for name in ("What", "Gate on the merged tree", "Produced by"):
        if not substantive(mapping.get(name, "")):
            errors.append(f"Fill in `## {name}` with actual information/results.")
    if "Produced by" in mapping:
        errors.extend(producer_problems(mapping["Produced by"], requires_cross_vendor_review))
    errors.extend(requirement_problems(body, bool(item.get("draft")), requirements))
    if has_placeholders(title + "\n" + body) or PLACEHOLDER.fullmatch(
        title.partition(":")[2].strip()
    ):
        errors.append("Replace unfilled TODO/TBD/PENDING or angle-bracket prompts.")
    return errors


PRODUCER_COLUMNS = ["role", "Environment", "Agent", "Model"]
PRODUCER_ROLES = {"builder", "reviewer", "security reviewer"}
# ponytail: the vendor is read from the Agent harness, not the Model, so a same-vendor model
# behind another harness passes (docs/engineering/orchestration.md, Reviewer independence).
AGENT_VENDORS = {
    "Claude Code": "Anthropic",
    "Codex": "OpenAI",
    "Devin": "Cognition",
    "Antigravity": "Google",
    "Kimi": "Moonshot",
    "Kimi Code": "Moonshot",
    "human": "human",
}
# A change to either needs a reviewer of another vendor (docs/engineering/evaluation-coverage.md,
# The case lifecycle). The workflow runs on master PRs, so it binds when the eval line lands there.
RUBRICS_PATH = "evals/rubrics.yaml"
CORPORA_DIR = "evals/corpora/"
# The one name shape the check reads; any other path under the directory needs review unread,
# so a name cannot steer the contents request to another file.
CORPUS_PATH = re.compile(r"evals/corpora/[a-z0-9_]+\.yaml")
# stdlib only (the workflow runs bare python3), so this reads one canonical spelling; an
# architecture test fails any version-one corpus it does not match, so none reaches review unseen.
V1_CORPUS = re.compile(r"^schema_version\s*:\s*1\s*(?:#.*)?$", re.M)


# What a PR must carry scales with its diff (docs/engineering/orchestration.md, What a change
# carries); thresholds are first guesses. Governance is the files that own the workflow, not
# every engineering document: the code map changes with the code it describes.
GOVERNANCE_PATH = re.compile(
    r"^(?:AGENTS\.md|CLAUDE\.md|\.github/pull_request_template\.md|\.agents/lanes\.md"
    r"|docs/engineering/(?:orchestration|review|conventions)\.md)$"
    r"|^\.agents/(?:runtimes|skills/nora-(?:work|dispatch|review|land|decision))/"
)
NOT_CODE_PATH = re.compile(r"^(?:tests/|docs/|\.agents/)|\.md$")
NOT_PRODUCT_PATH = re.compile(
    r"^(?:tests/|scripts/|\.github/|\.githooks/|docs/|\.agents/|\.claude/|\.codex/)|\.md$"
)
MIGRATION_PATH = re.compile(r"^nora/infra/sql/migrations/")
SECURITY_PATH = re.compile(
    r"^app/src/(?:app/api/|app/\[locale\]/login/|server/|proxy\.ts$)"
    r"|^(?:nora/web/|nora/app/api|deploy/ory/|nora/infra/ory/)"
    r"|^nora/.*(?:access|polic|persons|security|guards)\w*\.py$"
    r"|(?:^|[/_.-])o?auth(?!or)|egress|secret|credential|disclos"
)
REAL_CHANGE_LINES = 50
# A work issue: the private work repository, or a Linear issue opened before it existed.
EFFORT_RE = re.compile(r"\bNOR-\d+\b|\bmikeng-io/nora-work(?:#|/issues/)[1-9]\d*\b")


def diff_requirements(files: list[dict]) -> frozenset[str]:
    """What the changed files ask of the PR: `effort` (a work issue), `security` (a security
    reviewer) and `mixed-governance` (refused: workflow rules land apart from product code)."""
    paths = [changed["filename"] for changed in files]
    code_lines = sum(
        changed.get("additions", 0) + changed.get("deletions", 0)
        for changed in files
        if not NOT_CODE_PATH.search(changed["filename"])
    )
    found = set()
    if code_lines > REAL_CHANGE_LINES or any(MIGRATION_PATH.match(path) for path in paths):
        found.add("effort")
    if any(SECURITY_PATH.search(path) and not NOT_CODE_PATH.search(path) for path in paths):
        found.add("security")
    governance = any(GOVERNANCE_PATH.match(path) for path in paths)
    if governance and any(
        not GOVERNANCE_PATH.match(path) and not NOT_PRODUCT_PATH.search(path) for path in paths
    ):
        found.add("mixed-governance")
    return frozenset(found)


def requirement_problems(body: str, draft: bool, requirements: frozenset[str]) -> list[str]:
    """The diff's requirements, and on a ready PR the review record the merge relies on."""
    errors = []
    if "effort" in requirements and not EFFORT_RE.search(body):
        errors.append(
            "This is a real code change (over 50 changed lines outside tests and docs, or a "
            "migration): cite its work issue, `mikeng-io/nora-work#n` or `NOR-n` "
            "(docs/engineering/conventions.md, Work issues)."
        )
    if "mixed-governance" in requirements:
        errors.append(
            "Workflow rules (`AGENTS.md`, `.agents/lanes.md`, orchestration, review, conventions "
            "and their skills) land in their own PR, apart from product code."
        )
    if draft:
        return errors
    roles = {row[0] for row in producer_rows(dict(sections(body)).get("Produced by", ""))}
    if "reviewer" not in roles:
        errors.append("A ready PR names its reviewer: add a `reviewer` row to `## Produced by`.")
    if "security" in requirements and "security reviewer" not in roles:
        errors.append(
            "This change touches auth, access, disclosure or egress: add a `security reviewer` "
            "row (docs/engineering/orchestration.md, Review once before merging)."
        )
    review = dict(sections(body, levels=(2, 3))).get("Review", "")
    if not re.search(r"^Breaker:", review, re.M):
        errors.append(
            "A ready PR leads `### Review` with the circuit breaker's tally, including its "
            "`Breaker:` line (docs/engineering/orchestration.md, Circuit breaker)."
        )
    return errors


def producer_rows(text: str) -> list[list[str]]:
    rows = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in prose(text)
        if line.strip().startswith("|")
    ]
    return [row for row in rows[1:] if not all(set(cell) <= set("-: ") for cell in row)]


def producer_problems(text: str, requires_cross_vendor_review: bool = False) -> list[str]:
    """`## Produced by` is a table: one complete row per builder and reviewer."""
    header = next((line for line in prose(text) if line.strip().startswith("|")), "")
    if [cell.strip() for cell in header.strip().strip("|").split("|")] != PRODUCER_COLUMNS:
        return ["`## Produced by` must be the table `| role | Environment | Agent | Model |`."]
    errors = []
    body = producer_rows(text)
    if not any(row and row[0] == "builder" for row in body):
        errors.append("`## Produced by` must name at least one builder.")
    for row in body:
        if len(row) != len(PRODUCER_COLUMNS) or row[0] not in PRODUCER_ROLES:
            errors.append(
                f"`## Produced by` row {row!r} needs a role of builder, reviewer or security "
                "reviewer and four cells."
            )
            continue
        for column, cell in zip(PRODUCER_COLUMNS[1:], row[1:]):
            if not cell.strip(" -—"):
                errors.append(f"`## Produced by` {row[0]} row is missing its {column}.")
    if requires_cross_vendor_review:
        errors.extend(cross_vendor_problems(body))
    return errors


def cross_vendor_problems(body: list[list[str]]) -> list[str]:
    """A reviewer whose vendor differs from every builder's, with every agent known."""
    rows = [row for row in body if len(row) == len(PRODUCER_COLUMNS) and row[0] in PRODUCER_ROLES]
    unknown = sorted({row[2] for row in rows if row[2] and row[2] not in AGENT_VENDORS})
    if unknown:
        return [
            f"`## Produced by` names agent(s) {unknown} with no known vendor; "
            f"use one of {sorted(AGENT_VENDORS)}."
        ]
    builders = {AGENT_VENDORS[row[2]] for row in rows if row[0] == "builder" and row[2]}
    reviewers = {AGENT_VENDORS[row[2]] for row in rows if row[0] == "reviewer" and row[2]}
    if not reviewers:
        return [
            "This change needs a `reviewer` row in `## Produced by`: an eval case or "
            "`evals/rubrics.yaml` is reviewed by another vendor."
        ]
    if not reviewers - builders:
        return [
            "The `reviewer` row shares a vendor with a `builder` row; an eval case or "
            "`evals/rubrics.yaml` is reviewed by another vendor."
        ]
    return []


def issue_problems(item: dict) -> list[str]:
    errors = []
    labels = {label["name"] for label in item["labels"]} & (
        {"freeform", "design-anchored"} | PUBLIC_ISSUES.keys()
    )
    public = labels & PUBLIC_ISSUES.keys()
    if public:
        if not substantive(item["title"]):
            errors.append("Use a descriptive issue title.")
    elif not re.fullmatch(r"[^:\n]+: \S[^\n]*", item["title"].strip()):
        errors.append("Use an issue title shaped `<Area>: <the gap>`.")
    if has_placeholders(item["title"]) or PLACEHOLDER.fullmatch(
        item["title"].partition(":")[2].strip()
    ):
        errors.append("Replace unfilled prompts in the issue title.")
    if len(labels) != 1:
        errors.append(
            "Choose exactly one issue form: bug, enhancement, freeform or design-anchored."
        )
    body = item.get("body") or ""
    mapping = dict(sections(body, levels=(2, 3), include_code=bool(public)))
    design = "design-anchored" in labels
    required = PUBLIC_ISSUES[sorted(public)[0]] if public else (DESIGN if design else FREEFORM)
    if design:
        anchor = re.search(r"^\*\*Design:\*\* (.+)$", body, re.M)
        if not anchor or not substantive(anchor[1]) or has_placeholders(anchor[1]):
            required = ["Design anchor", "What it covers", *required]
    # Area is already supplied by the title; CLI/API users need not duplicate it.
    for name in required:
        text = mapping.get(name, "").strip()
        uncertain = name in {
            "Shape",
            "Decisions to record",
            "Not built",
            "Depends on / feeds",
            "Not in this issue",
        } and text.lower() in {"#tbd", "tbd", "none", "nothing", "undecided", "n/a"}
        if not uncertain and (not substantive(text) or has_placeholders(text)):
            errors.append(f"Complete the `{name}` section using the matching issue form.")
    return errors


def style_advice(body: str) -> list[str]:
    advice = []
    if any(len(line) > 160 for line in prose(body)):
        advice.append("Consider wrapping long prose lines for easier review.")
    if any(line.endswith((" ", "\t")) for line in body.splitlines()):
        advice.append("Consider removing trailing whitespace.")
    return advice


def api(method: str, path: str, body=None):
    # GitHub supplies the API origin; contribution text never controls request URLs.
    origin = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    request = urllib.request.Request(  # noqa: S310 -- trusted GitHub API origin
        origin + path,
        method=method,
        headers={
            "Authorization": "Bearer " + os.environ["GH_TOKEN"],
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        data=json.dumps(body).encode() if body is not None else None,
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 -- trusted GitHub origin
        data = response.read()
    return json.loads(data) if data else None


def save_text(item: dict) -> None:
    if directory := os.environ.get("RUNNER_TEMP"):
        Path(directory, "nora-contribution.md").write_text(
            item["title"] + "\n\n" + (item.get("body") or ""), encoding="utf-8"
        )


def contents_path(repository: str, path: str, ref: str) -> str:
    """The contents request for `path` at `ref`, with the path quoted to stay one segment run."""
    return f"/repos/{repository}/contents/{quote(path, safe='/')}?ref={quote(ref, safe='')}"


def changed_files(github, repository: str, number: int) -> list[dict]:
    """Every file the PR changes; a PR past the pages read fails rather than pass unread."""
    found, page = [], 1
    while page <= 30:
        files = github("GET", f"/repos/{repository}/pulls/{number}/files?per_page=100&page={page}")
        found.extend(files)
        if len(files) < 100:
            return found
        page += 1
    raise ValueError("pull request changes more files than the check reads")


def requires_cross_vendor_review(
    github, repository: str, number: int, head_sha: str, files: list[dict] | None = None
) -> bool:
    """True when the PR changes `evals/rubrics.yaml`, a version-one eval corpus or any other path
    under `evals/corpora/` than a `[a-z0-9_]+.yaml` file; a removed file is a retirement.

    The head is not on disk, so a corpus's version is read at the head SHA; a failed read fails."""
    for changed in changed_files(github, repository, number) if files is None else files:
        path = changed["filename"]
        if changed["status"] == "removed":
            continue
        if path == RUBRICS_PATH:
            return True
        if path.startswith(CORPORA_DIR) and not CORPUS_PATH.fullmatch(path):
            return True
        if CORPUS_PATH.fullmatch(path):
            blob = github("GET", contents_path(repository, path, head_sha))
            if blob.get("encoding") != "base64":
                raise ValueError(f"cannot read {path} at the head commit")
            text = base64.b64decode(blob["content"]).decode("utf-8")
            if V1_CORPUS.search(text):
                return True
    return False


def check_pr(github, repository: str, number: int, event_head: str = "",
             event_draft: bool = False) -> int:
    try:
        item = github("GET", f"/repos/{repository}/pulls/{number}")
    except Exception:
        # An edit can invalidate metadata without changing SHA. Replace any old green result.
        if event_head:
            github(
                "POST",
                f"/repos/{repository}/check-runs",
                {
                    "name": "PR content",
                    "head_sha": event_head,
                    "status": "completed",
                    "conclusion": "failure",
                    "output": {
                        "title": "PR content unavailable",
                        "summary": "Current metadata could not be read. Re-run this check.",
                    },
                },
            )
        raise
    # The job is named for the event's draft state, so its verdict must judge that same state.
    # A dispatch has none and runs under the required name: it judges by the ready rules.
    draft = item["draft"] = event_draft
    save_text(item)

    def publish(conclusion: str, title: str, summary: str) -> None:
        # One POST with the final result: PATCHing a just-created run can 404
        # before GitHub makes it readable.
        github(
            "POST",
            f"/repos/{repository}/check-runs",
            {
                "name": "PR content",
                "head_sha": item["head"]["sha"],
                "status": "completed",
                "conclusion": conclusion,
                "completed_at": datetime.now(UTC).isoformat(),
                "output": {"title": title, "summary": summary},
            },
        )

    try:
        # Private Apps cannot be looked up with this repository's GITHUB_TOKEN.
        # Pin GitHub's immutable bot user ID in trusted repository settings instead.
        user_id = os.environ.get("RELEASE_APP_BOT_USER_ID", "")
        author = item["user"]["login"]
        login = author if user_id.isdecimal() and str(item["user"].get("id")) == user_id else ""
        commits, page = [], 1
        while page <= 10:
            batch = github(
                "GET", f"/repos/{repository}/pulls/{number}/commits?per_page=100&page={page}"
            )
            commits.extend(batch)
            if len(batch) < 100:
                break
            page += 1
        files = changed_files(github, repository, number)
        errors = pr_problems(
            item,
            repository,
            release_login=login,
            commits=commits,
            requires_cross_vendor_review=requires_cross_vendor_review(
                github, repository, number, item["head"]["sha"], files
            ),
            requirements=diff_requirements(files),
        )
        summary = (
            "\n".join(f"- {error}" for error in errors)
            or "Title and body follow the contribution rules."
        )
        advice = style_advice(item.get("body") or "")
        if advice:
            summary += "\n\nAdvisory style suggestions:\n" + "\n".join(f"- {x}" for x in advice)
    except Exception:
        publish(
            "failure",
            "Metadata validation unavailable",
            "Validation failed to complete. Resolve the API error and rerun.",
        )
        raise
    # Each failed job emails the owner, and nobody can merge a draft: it only reports.
    refused = "neutral" if draft else "failure"
    publish(
        refused if errors else "success",
        "PR content needs changes" if errors else "PR content follows the rules",
        summary,
    )
    print(summary)
    return int(bool(errors) and not draft)


def check_issue(github, repository: str, number: int) -> int:
    item = github("GET", f"/repos/{repository}/issues/{number}")
    if "pull_request" in item:
        raise ValueError("Issue feedback cannot be used for pull requests")
    save_text(item)
    errors = issue_problems(item)
    label_path = f"/repos/{repository}/issues/{number}/labels"
    labelled = any(label["name"] == NEEDS_INFO for label in item["labels"])
    if errors and not labelled:
        github("POST", label_path, {"labels": [NEEDS_INFO]})
    elif not errors and labelled:
        github("DELETE", f"{label_path}/{NEEDS_INFO}")
    comments, page = [], 1
    while True:
        batch = github(
            "GET", f"/repos/{repository}/issues/{number}/comments?per_page=100&page={page}"
        )
        comments.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    own = next(
        (
            x
            for x in comments
            if x["user"]["login"] == "github-actions[bot]" and x["body"].startswith(MARKER)
        ),
        None,
    )
    if errors:
        body = (
            MARKER
            + "\nPlease complete the issue information:\n\n"
            + "\n".join(f"- {x}" for x in errors)
        )
        body += (
            "\n\nThis issue is labelled `needs-info` and remains open. "
            "Complete the matching issue form; the label and this comment clear automatically. "
            "See CONTRIBUTING.md."
        )
        if own and own["body"] != body:
            github("PATCH", f"/repos/{repository}/issues/comments/{own['id']}", {"body": body})
        elif not own:
            github("POST", f"/repos/{repository}/issues/{number}/comments", {"body": body})
    elif own:
        github("DELETE", f"/repos/{repository}/issues/comments/{own['id']}")
    print("\n".join(errors) or "Issue information is complete.")
    return 0  # Missing issue information is advisory; no close/lock action exists.


def main() -> int:
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    name = os.environ["GITHUB_EVENT_NAME"]
    if name == "workflow_dispatch":
        kind, number = event["inputs"]["kind"], int(event["inputs"]["number"])
    else:
        kind = "pr" if name == "pull_request_target" else "issue"
        number = event["pull_request" if kind == "pr" else "issue"]["number"]
    if number < 1 or kind not in {"pr", "issue"}:
        raise ValueError("Expected a positive contribution number and pr/issue kind")
    repository = os.environ["GITHUB_REPOSITORY"]
    pull = event.get("pull_request", {})
    return (
        check_pr(api, repository, number, pull.get("head", {}).get("sha", ""),
                 bool(pull.get("draft")))
        if kind == "pr"
        else check_issue(api, repository, number)
    )


def spelling() -> int:
    path = Path(os.environ["RUNNER_TEMP"], "nora-contribution.md")
    if not path.exists():
        return 0
    try:
        result = subprocess.run(  # noqa: S603 -- fixed tool, version and trusted temp filename
            [
                shutil.which("uvx") or "/usr/bin/uvx",
                "--from",
                "codespell==2.4.3",
                "codespell",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            print(
                "::warning::Spelling suggestions or tool errors are advisory; see the job summary."
            )
        with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
            summary.write(
                "\n<details><summary>Advisory spelling output</summary><pre>"
                + html.escape(result.stdout + result.stderr)
                + "</pre></details>\n"
            )
    except OSError:
        print("::warning::Advisory spelling tool unavailable.")
    return 0


if __name__ == "__main__":
    sys.exit(spelling() if sys.argv[1:] == ["--spelling"] else main())
