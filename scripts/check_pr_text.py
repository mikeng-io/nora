"""Judge a pull request's title and body before they are posted.

`pr-metadata` gives its verdict only after GitHub has the text, and each miss emails the
owner. This applies the same rules, unpacked from `origin/master` as GitHub does, to the
local branch, commits and files. It uses no token or network and posts nothing.
"""

from __future__ import annotations

import argparse
import base64
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import unquote

RULES = "origin/master"
RULE_PATHS = ("scripts", ".github/pull_request_template.md")
UNDER_RULES = "NORA_PR_TEXT_RULES"
# Above this GitHub's contents API sends no text, and the rule refuses what it cannot read.
MAX_CONTENTS = 1_000_000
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
                    "commit": {"message": message},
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
            ref, name = unquote(match[2]), unquote(match[1])
            mode, _, _, size = git("ls-tree", "-l", "-z", ref, name).split("\t")[0].split()
            # GitHub follows a link and this does not, so a link counts as unreadable too.
            if mode == "120000" or int(size) > MAX_CONTENTS:
                return {"encoding": "none"}
            text = git("show", f"{ref}:{name}")
            return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}
        page = int(path.rpartition("=")[2])
        return files[(page - 1) * 100 : page * 100]

    return read


def problems(title: str, body: str, base: str) -> list[str]:
    # Resolved from the unpacked rules: see `main`.
    from scripts.check_contribution_content import pr_problems, requires_cross_vendor_review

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


def run_under_master_rules(argv: list[str]) -> int:
    """Run this file again with `scripts` and the template taken from master."""
    archive = subprocess.run(  # noqa: S603 -- fixed executable and arguments
        ["git", "archive", RULES, *RULE_PATHS],  # noqa: S607 -- git comes from PATH
        capture_output=True,
        check=True,
    ).stdout
    with tempfile.TemporaryDirectory() as rules:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(rules, filter="data")
        # `-P` keeps this checkout's own `scripts` off the import path.
        return subprocess.run(  # noqa: S603 -- this interpreter and this file
            [sys.executable, "-P", __file__, *argv],
            env={**os.environ, "PYTHONPATH": rules, UNDER_RULES: "1"},
            check=False,
        ).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("body", type=Path, help="file holding the pull request body")
    parser.add_argument("--title", required=True)
    parser.add_argument("--base", default="origin/master", help="the branch it merges into")
    argv = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(argv)
    if UNDER_RULES not in os.environ:
        return run_under_master_rules(argv)
    found = problems(args.title, args.body.read_text(encoding="utf-8"), args.base)
    print("\n".join(f"- {problem}" for problem in found) or "PR text follows the rules.")
    return int(bool(found))


if __name__ == "__main__":
    raise SystemExit(main())
