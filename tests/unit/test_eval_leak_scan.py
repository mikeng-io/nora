"""The wire scan bounds each timestamp form at the stimulus's moving clock."""

import json
from datetime import UTC, datetime

from evals.leak_scan import scan_requests


def test_scan_uses_case_wall_elapsed_time_and_utc_plus_fourteen():
    anchor_ms = int(datetime(2026, 8, 4, 12, tzinfo=UTC).timestamp() * 1000)
    case = {"case_id": "generated", "run_id": "generated"}
    body = json.dumps({"messages": [{
        "content": (
            "2026-08-04T12:02:00Z 2026-08-04T12:02:00.001+00:00 "
            f"2026-08-05 2026-08-06 {anchor_ms + 120_000} {anchor_ms + 120_001} "
            f"sha{anchor_ms + 140_000}hash"
        ),
    }]})
    counts = scan_requests([
        case | {"kind": "stimulus.started", "time_ns": 0, "at_ms": anchor_ms},
        case | {"name": "nora.model.request", "time_ns": 60_000_000_000,
                "attributes": {"nora.model.request.body": body}},
    ])
    assert (counts.requests, counts.aware, counts.date, counts.epoch_ms, counts.unavailable) == (
        1, 1, 1, 1, 0,
    )



def test_scan_moves_the_anchor_at_a_journey_clock_advance():
    case = {"case_id": "generated", "run_id": "generated"}
    anchor_ms = 1_760_000_000_000
    advanced = anchor_ms + 86_400_000
    counts = scan_requests([
        case | {"kind": "stimulus.started", "time_ns": 0, "at_ms": anchor_ms},
        case | {"kind": "stimulus.advanced", "time_ns": 1_000_000_000, "at_ms": advanced},
        case | {"name": "nora.model.request", "time_ns": 2_000_000_000,
                "attributes": {"nora.model.request.body": json.dumps({"time": advanced + 1_000})}},
    ])
    assert (counts.requests, counts.leaks, counts.unavailable) == (1, 0, 0)
