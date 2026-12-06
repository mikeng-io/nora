"""Bounded automatic CI baseline; complete backend acceptance is manual."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tests.architecture.test_ci_runs_the_plumbing_guards import PLUMBING_GUARDS

# Measured slow modules in hosted runs 43459625923 and 43471519120.
# They remain in `pytest_gate`'s complete suite, run through workflow_dispatch.
ON_DEMAND = (
    "test_adoption.py",
    "test_bridge_capture_review.py",
    "test_cognition_failure_backoff.py",
    "test_cognition_loop_eval.py",
    "test_computerd_instance.py",
    "test_dreamer_runtime.py",
    "test_engagement_pipeline.py",
    "test_eval_main_budget.py",
    "test_eval_main_shared_db_guard.py",
    "test_fire_path.py",
    "test_generate_image_description.py",
    "test_memory_search_tool.py",
    "test_nora_computer_backup.py",
    "test_nora_computer_lifecycle.py",
    "test_nora_computer_script.py",
    "test_pii_scan.py",
    "test_pr584_astra_readiness.py",
    "test_profile_coverage.py",
    "test_release_deployment.py",
    "test_rollup_determinism.py",
    "test_room_list_and_read.py",
    "test_runtime.py",
    "test_scoped_computer.py",
    "test_summons_occasion.py",
    "test_testmon_selection.py",
)


_RECORD_RUN = "47614444549"


def main() -> int:
    # Spike: run the recorded fast class (tests under 0.1 s on the master
    # complete run above) and report its wall time and failures. Never merged.
    import json
    import os
    import tempfile
    import time
    import xml.etree.ElementTree as ET

    record = Path(tempfile.mkdtemp())
    subprocess.run(  # noqa: S603,S607
        ["gh", "run", "download", _RECORD_RUN, "-p", "backend-acceptance-shard-*",
         "-D", str(record)],
        check=True,
    )
    slow, fast_files = [], set()
    for report in sorted(record.glob("*/phase-*.xml")):
        for case in ET.parse(report).iter("testcase"):  # noqa: S314 -- owned pytest report
            if float(case.get("time") or 0) >= 0.1:
                slow.append([case.get("file"), case.get("name")])
            else:
                fast_files.add(case.get("file"))
    slow_path = record / "slow.json"
    slow_path.write_text(json.dumps(slow))
    targets = sorted(target for target in fast_files if Path(target).is_file())
    env = dict(os.environ, PYTEST_ADDOPTS="-p scripts.fast_probe",
               NORA_FAST_PROBE=str(slow_path))
    command = [
        sys.executable, "-m", "scripts.pytest_gate", "--junit-dir", "backend-results",
        *targets,
    ]
    started = time.monotonic()
    code = subprocess.run(command, env=env).returncode  # noqa: S603
    print(f"fast-class probe: {len(targets)} files, {len(slow)} slow tests deselected, "
          f"exit {code}, {time.monotonic() - started:.0f} s wall", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
