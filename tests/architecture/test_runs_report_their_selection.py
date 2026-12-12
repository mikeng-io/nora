"""The affected run's summary says what it selected, what it did not run, and why it is red."""

from __future__ import annotations

from scripts import ci_affected
from tests.architecture.test_ci_plan_ledger import (
    AFFECTED_FILES,
    ENTRY,
    NAME,
    NODE,
    affected_ledger,
    affected_plan,
    shard_report,
)

NEEDS = {"affected-plan": {"result": "success"}, "affected-shard": {"result": "failure"}}


def _summary(root) -> list[str]:
    return ci_affected.judge(root, NEEDS, 1)[1]


def test_the_summary_states_the_commits_and_the_selections_share(tmp_path):
    affected_plan(tmp_path)
    affected_ledger(tmp_path)
    for shard in range(3):
        shard_report(tmp_path, shard, 1, {"test_ok": "passed"})
    lines = _summary(tmp_path)
    assert lines[:6] == [
        "### Affected acceptance",
        f"Base: {'a' * 40}",
        f"Head: {'b' * 40}",
        "Test files selected: 3 of 10",
        "Recorded seconds selected: 30 of 100 (30.0%)",
        "Shards: 3",
    ]


def test_an_all_selection_names_its_cause_and_unrecorded_files(tmp_path):
    affected_plan(tmp_path, selection="ALL", cause="Makefile selects every test",
                  unrecorded=[AFFECTED_FILES[2]])
    affected_ledger(tmp_path)
    lines = _summary(tmp_path)
    assert "Selection: ALL (Makefile selects every test)" in lines
    assert "Files without a recorded duration, counted at the mean: 1" in lines


def test_a_plan_without_durations_says_it_split_by_file_count(tmp_path):
    affected_plan(tmp_path, suite_seconds=None, selected_seconds=None,
                  durations="the duration record is empty, invalid or sums to zero")
    affected_ledger(tmp_path)
    assert ("Recorded seconds: unavailable (the duration record is empty, invalid or sums "
            "to zero); split by file count") in _summary(tmp_path)


def test_the_summary_counts_skips_and_lists_skipped_and_deselected_files(tmp_path):
    deselected = "tests/test_smoke_example.py"
    shards = [[file] for file in AFFECTED_FILES]
    shards[2].append(deselected)
    affected_plan(tmp_path, shards=shards)
    affected_ledger(tmp_path)
    shard_report(tmp_path, 0, 1, {NAME: "passed", "test_later": "skipped"})
    shard_report(tmp_path, 1, 1, {"test_a": "skipped", "test_b": "skipped"})
    shard_report(tmp_path, 2, 1, {"test_ok": "passed"}, deselected=(deselected,))
    green, lines = ci_affected.judge(tmp_path, NEEDS, 1)
    assert green, lines
    assert lines[lines.index("Skipped tests: 3"):lines.index("Skipped tests: 3") + 5] == [
        "Skipped tests: 3",
        "Files whose every test skipped: 1",
        f"- every test skipped: {AFFECTED_FILES[1]}",
        "Fully deselected files: 1",
        f"- fully deselected: {deselected}",
    ]


def test_a_release_summary_says_nothing_is_owed(tmp_path):
    affected_plan(tmp_path, files=(), release=True)
    affected_ledger(tmp_path)
    green, lines = ci_affected.judge(
        tmp_path, {**NEEDS, "affected-shard": {"result": "skipped"}}, 1,
    )
    assert green
    assert lines == [
        "### Affected acceptance",
        f"Base: {'a' * 40}",
        f"Head: {'b' * 40}",
        "Release PR: nothing is owed here; it waits for the complete run at its base.",
        "Verdict: green",
    ]


def test_red_tests_carry_their_shard_and_a_foreign_signature_is_labelled(tmp_path):
    other = "tests/unit/test_gizmo.py::test_broken"
    affected_plan(tmp_path)
    affected_ledger(tmp_path, ENTRY)
    shard_report(tmp_path, 0, 1, {NAME: "failure"}, line=19)
    shard_report(tmp_path, 1, 1, {"test_ok": "passed"})
    shard_report(tmp_path, 2, 1, {"test_broken": "failure"})
    green, lines = ci_affected.judge(tmp_path, NEEDS, 1)
    assert not green
    ledger = lines[lines.index("### Backend ledger"):]
    assert ledger == [
        "### Backend ledger",
        "Verdict: red",
        "Uncovered or repeated failures: 2",
        f"- red: {other!r} (shard 2)",
        f"- red: {NODE!r} (shard 0) — its ledger entry has a different signature",
        "Covered failures: 0",
        "Noise: 0",
    ]
