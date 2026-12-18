"""Judge a pull request's title and body before they are posted.

`pr-metadata` runs the same rules only after GitHub has the text, and every miss emails
the repository owner. This reads the branch, its commits and its changed files from the
local checkout, so it needs no token, no network and no pull request. It posts nothing.
"""

from __future__ import annotations

import argparse
import base64
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote

from scripts.check_contribution_content import pr_problems, requires_cross_vendor_review

REPOSITORY = "local"
CONTENTS = re.compile(rf"/repos/{REPOSITORY}/contents/([^?]+)\?ref=(.+)")


def git(*args: str) -> str:
    return subprocess.run(  # noqa: S603 -- fixed executable, no shell
        ["git", *args],  # noqa: S607 -- git comes from the developer's PATH
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def commits(base: str) -> list[dict]:
    """The commits GitHub would list for this pull request, in its response shape."""
    found = []
    for entry in git("log", "-z", "--reverse", "--format=%H%n%P%n%B", f"{base}..HEAD").split("\0"):
        if entry:
            sha, parents, message = entry.split("\n", 2)
            found.append(
                {
                    "sha": sha,
                    "parents": [{"sha": parent} for parent in parents.split()],
                    "commit": {"message": message.strip()},
                }
            )
    return found


def local_github(base: str):
    """Answer the two reads of `requires_cross_vendor_review` from the checkout."""
    # Without rename detection a renamed case is a removal and an addition, so its new
    # path is still judged.
    fields = git("diff", "-z", "--no-renames", "--name-status", f"{base}...HEAD").split("\0")
    files = [
        {"filename": path, "status": "removed" if status == "D" else "modified"}
        for status, path in zip(fields[::2], fields[1::2], strict=False)
    ]

    def read(_method: str, path: str):
        if match := CONTENTS.fullmatch(path):
            text = git("show", f"{unquote(match[2])}:{unquote(match[1])}")
            return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}
        page = int(path.rpartition("=")[2])
        return files[(page - 1) * 100 : page * 100]

    return read


def problems(title: str, body: str, base: str) -> list[str]:
    head = git("rev-parse", "HEAD").strip()
    item = {
        "title": title,
        "body": body,
        "head": {"sha": head, "ref": git("branch", "--show-current").strip()},
        "user": {"login": "", "type": "User"},
        "labels": [],
    }
    return pr_problems(
        item,
        REPOSITORY,
        commits=commits(base),
        requires_cross_vendor_review=requires_cross_vendor_review(
            local_github(base), REPOSITORY, 0, head
        ),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("body", type=Path, help="file holding the pull request body")
    parser.add_argument("--title", required=True)
    parser.add_argument("--base", default="origin/master", help="the branch it merges into")
    args = parser.parse_args(argv)
    found = problems(args.title, args.body.read_text(encoding="utf-8"), args.base)
    print("\n".join(f"- {problem}" for problem in found) or "PR text follows the rules.")
    return int(bool(found))


if __name__ == "__main__":
    raise SystemExit(main())
