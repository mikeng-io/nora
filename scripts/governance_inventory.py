"""List PRs the workflow cannot trace: real code with no work issue, a missing reviewer,
security reviewer or breaker tally, or workflow rules inside product code. Read-only; it
applies the PR content check's rules. Run at each handoff: `--days 7`. The other side
(work issues In progress whose PRs all merged) is read by the orchestrator in the tracker.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import UTC, datetime, timedelta

from scripts.check_contribution_content import (
    changed_files,
    diff_requirements,
    requirement_problems,
)

REPOSITORY = "mikeng-io/nora"
# The authors the content check exempts (release-please and Dependabot).
BOTS = {"app/nora-releases", "app/dependabot", "app/github-actions"}


def github(_method: str, path: str):
    return json.loads(
        subprocess.run(  # noqa: S603 -- fixed executable, no shell
            ["gh", "api", path],  # noqa: S607 -- gh comes from PATH
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )


def pull_requests(state: str, since: str) -> list[dict]:
    search = f"merged:>={since}" if state == "merged" else "is:open"
    return json.loads(
        subprocess.run(  # noqa: S603 -- fixed executable, no shell
            [  # noqa: S607 -- gh comes from PATH
                "gh",
                "pr",
                "list",
                "-R",
                REPOSITORY,
                "--state",
                state,
                "--base",
                "master",
                "--search",
                search,
                "--limit",
                "500",
                "--json",
                "number,title,body,isDraft,author,url",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=7, help="merged PRs from this many days")
    args = parser.parse_args()
    since = (datetime.now(UTC) - timedelta(days=args.days)).date().isoformat()
    gaps = 0
    for state in ("open", "merged"):
        for item in pull_requests(state, since):
            if item["author"]["login"] in BOTS:
                continue
            requirements = diff_requirements(changed_files(github, REPOSITORY, item["number"]))
            draft = state == "open" and item["isDraft"]
            found = requirement_problems(item["body"] or "", draft, requirements)
            if found:
                gaps += 1
                print(f"#{item['number']} {state} {item['title']}\n  {item['url']}")
                print("\n".join(f"  - {problem}" for problem in found))
    print(f"{gaps} PR(s) with gaps since {since}.")
    return int(bool(gaps))


if __name__ == "__main__":
    raise SystemExit(main())
