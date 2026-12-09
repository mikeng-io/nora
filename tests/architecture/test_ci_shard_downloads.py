"""Shard report downloads, in both layouts download-artifact produces."""

from __future__ import annotations

import pytest

from scripts import ci_ledger
from tests.architecture.test_ci_plan_ledger import NAME, _xml


def test_a_twelve_shard_complete_run_still_reads_every_shard(tmp_path):
    from scripts.ci_shards import SHARDS

    reports = tmp_path / "backend-reports"
    for index in range(SHARDS):
        shard = reports / f"backend-acceptance-shard-{index}-1"
        shard.mkdir(parents=True)
        (shard / "phase-0.xml").write_bytes(_xml({f"{NAME}[{index}]": "passed"}))
        (shard / "pytest-exit").write_text("0")
    attempts = ci_ledger.downloaded_attempts(reports, 1, sharded=True)
    assert len(attempts) == 1 and len(attempts[0].passed) == SHARDS
    with pytest.raises(ValueError, match="missing shard report evidence"):
        ci_ledger.downloaded_attempts(reports, 1, sharded=True, count=SHARDS + 1)


def test_a_lone_shard_unpacked_without_its_folder_is_read(tmp_path):
    reports = tmp_path / "backend-reports"
    reports.mkdir()
    (reports / "phase-0.xml").write_bytes(_xml({NAME: "passed"}))
    (reports / "pytest-exit").write_text("0")
    attempts = ci_ledger.downloaded_attempts(reports, 2, sharded=True, count=1)
    assert len(attempts) == 1 and len(attempts[0].passed) == 1
    with pytest.raises(ValueError, match="missing shard report evidence"):
        ci_ledger.downloaded_attempts(reports, 2, sharded=True, count=2)
