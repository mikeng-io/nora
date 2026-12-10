"""The complete suite's file assignment and push classification."""

from __future__ import annotations

import subprocess
from pathlib import Path

from scripts import ci_plan
from scripts.ci_shards import plan_shards


def test_shards_balance_recorded_cost():
    durations = {f"test_{i}.py": cost for i, cost in enumerate([80, 79, 50, 41, 1, 1])}
    shards = plan_shards(list(durations), 3, durations)
    assert sorted(file for shard in shards for file in shard) == sorted(durations)
    assert [sum(durations[file] for file in shard) for shard in shards] == [81, 80, 91]


def test_shards_split_by_file_count_without_durations():
    files = [f"test_{i}.py" for i in range(10)]
    shards = plan_shards(files, 3, {})
    assert sorted(file for shard in shards for file in shard) == files
    assert sorted(map(len, shards)) == [3, 3, 4]


def test_an_oversized_file_does_not_unbalance_the_other_shards():
    durations = {f"test_{i}.py": cost for i, cost in enumerate([999, 1, 1, 1, 1, 1])}
    shards = plan_shards(list(durations), 3, durations)
    costs = [sum(durations[file] for file in shard) for shard in shards]
    assert sorted(costs) == [2, 3, 999]
    assert max(costs) <= sum(durations.values()) / 3 + max(durations.values())


def test_only_code_changing_pushes_request_the_complete_run(tmp_path: Path):
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()  # noqa: S603

    def commit() -> str:
        git("add", ".")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    git("config", "user.name", "Synthetic")
    git("config", "user.email", "synthetic@example.invalid")
    manifest = tmp_path / ".release-please-manifest.json"
    manifest.write_text('{\n  ".": "1.0.0"\n}\n')
    base = commit()
    manifest.write_text('{\n  ".": "1.0.1"\n}\n')
    release = commit()
    docs = tmp_path / "README.md"
    docs.write_text("# Example\n")
    docs_only = commit()
    (tmp_path / "module.py").write_text("CONSTANT = 1\n")
    code = commit()

    assert not ci_plan.complete_on_push(
        tmp_path, {"before": base, "after": release}, [manifest.name], docs_only=False,
    )
    assert not ci_plan.complete_on_push(
        tmp_path, {"before": release, "after": docs_only}, [docs.name], docs_only=True,
    )
    assert ci_plan.complete_on_push(
        tmp_path, {"before": docs_only, "after": code}, ["module.py"], docs_only=False,
    )
