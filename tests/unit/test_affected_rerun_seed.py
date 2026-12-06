"""Seeded evidence for NOR-155: fails on a run's first attempt, passes when its shard is re-run."""

import os


def test_fails_on_the_first_attempt_and_passes_on_the_rerun():
    assert os.environ.get("GITHUB_RUN_ATTEMPT") != "1", "seeded first-attempt failure"
