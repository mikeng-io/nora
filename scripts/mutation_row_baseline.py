"""Every test file is named by a mutation row, or listed in a baseline that only shrinks.

A row names a file when the file is a positional pytest argument of its `target`.
The rule reads only the tree; `--base SHA` is the pull-request check that the
baseline gained no entry against the base commit.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

BASELINE = "tests/mutation_row_baseline.txt"
TABLES = "scripts/mutations"
_FLAGS = frozenset({
    "--lf", "--ff", "--last-failed", "--failed-first", "--exitfirst", "--quiet",
    "--verbose", "--showlocals",
})
_SHORT_FLAGS = frozenset("xqvsl")


def find_test_files(root: Path) -> set[str]:
    """Every path under `tests/` the shard planner runs, by its two file patterns."""
    return {
        path.relative_to(root).as_posix()
        for pattern in ("test_*.py", "*_test.py")
        for path in (root / "tests").rglob(pattern)
    }


def _takes_value(option: str) -> bool:
    """Whether the next word is this option's value; an unknown option takes one."""
    if "=" in option or option in _FLAGS:
        return False
    return not set(option[1:]) <= _SHORT_FLAGS


def named_files(target: str) -> set[str]:
    """The files a row's `target` passes to pytest; a `go:` target names none."""
    if target.startswith("go:"):
        return set()
    words = iter(target.split())
    named: set[str] = set()
    for word in words:
        if not word.startswith("-"):
            named.add(word.split("::")[0])
        elif _takes_value(word):
            next(words, None)
    return named


def rows_name(root: Path) -> set[str]:
    """Every file some row of some mutation table names."""
    return {
        path
        for table in sorted((root / TABLES).glob("*.json"))
        for row in json.loads(table.read_text())
        for path in named_files(row["target"])
    }


def read_baseline(root: Path) -> list[str] | None:
    """The baseline's lines, or None when the file is missing."""
    path = root / BASELINE
    return path.read_text().splitlines() if path.is_file() else None


def rule_problems(tests: set[str], named: set[str], baseline: list[str] | None) -> list[str]:
    """Why the tree breaks the rule, one line each; empty means it holds."""
    if baseline is None:
        return [f"{BASELINE} is missing; it lists the test files no row names yet"]
    listed = set(baseline)
    return [
        *(f"{path}: no mutation row names it; add a row under {TABLES}/"
          for path in sorted(tests - named - listed)),
        *(f"{path}: listed {count} times in {BASELINE}"
          for path, count in sorted(Counter(baseline).items()) if count > 1),
        *(f"{path}: a row names it now; delete its line from {BASELINE}"
          for path in sorted(listed & named)),
        *(f"{path}: not a test file; delete its line from {BASELINE}"
          for path in sorted(listed - tests)),
    ]


def added_entries(base: str | None, head: str) -> list[str]:
    """Baseline lines the head has and the base lacks; a base without the file admits all."""
    if base is None:
        return []
    return sorted(set(head.splitlines()) - set(base.splitlines()))


def _baseline_at(repo: Path, sha: str) -> str | None:
    """The baseline's text at an immutable commit, or None when that commit has none."""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("expected an immutable base commit SHA")

    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 - fixed git argv, repo-local
            ["git", *args], cwd=repo, capture_output=True, text=True, check=True,  # noqa: S607
        ).stdout

    if not git("ls-tree", sha, "--", BASELINE):
        return None
    return git("show", f"{sha}:{BASELINE}")


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "--base":
        print("usage: python -m scripts.mutation_row_baseline --base <sha>", file=sys.stderr)
        return 2
    repo = Path.cwd()
    try:
        added = added_entries(_baseline_at(repo, argv[1]), (repo / BASELINE).read_text())
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"mutation row baseline unavailable: {exc}")
        return 1
    for path in added:
        print(f"mutation row baseline: {path} was added; give it a mutation row instead")
    return int(bool(added))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
