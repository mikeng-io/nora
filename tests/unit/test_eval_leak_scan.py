"""The wire scan bounds each timestamp form at the stimulus's moving clock."""

import json
from datetime import UTC, datetime

import pytest

from evals.leak_scan import scan_requests


def _scan(at: datetime, body: dict, elapsed_ns: int = 0):
    case = {"case_id": "generated", "run_id": "generated"}
    return scan_requests([
        case | {"kind": "stimulus.started", "time_ns": 0, "at_ms": int(at.timestamp() * 1000)},
        case | {"name": "nora.model.request", "time_ns": elapsed_ns,
                "attributes": {"nora.model.request.body": json.dumps(body)}},
    ])


def test_scan_uses_case_wall_elapsed_time_and_utc_plus_fourteen():
    anchor = datetime(2026, 8, 4, 12, tzinfo=UTC)
    anchor_ms = int(anchor.timestamp() * 1000)
    body = {"messages": [{
        "content": (
            "2026-08-04T12:02:00Z 2026-08-04T12:02:00.001+00:00 "
            f"2026-08-05 2026-08-06 {anchor_ms + 120_000} {anchor_ms + 120_001} "
            f"sha{anchor_ms + 140_000}hash"
        ),
    }], "at_ms": anchor_ms + 120_001}
    counts = _scan(anchor, body, elapsed_ns=60_000_000_000)
    assert (counts.requests, counts.iso, counts.epoch_ms, counts.content, counts.unavailable) == (
        1, 1, 1, 2, 0,
    )
    assert counts.leaks == 2


_LAST_MINUTE = datetime(2026, 10, 2, 15, 59, tzinfo=UTC)  # 23:59 HKT
_EARLY = datetime(2026, 10, 2, 0, 2, tzinfo=UTC)  # 08:02 HKT


@pytest.mark.parametrize(("at", "text", "leaks", "content"), [
    (_LAST_MINUTE, "2026-10-03 Sat 00:01 (in 2m)", 1, 0),
    (_LAST_MINUTE, "2026-10-02 Fri 23:58 (1m ago)", 0, 0),
    (_LAST_MINUTE, "2026-10-02T16:01Z", 1, 0),
    (_LAST_MINUTE, "2026-10-02T16:00Z", 0, 0),
    (_LAST_MINUTE, "back at 16:01", 0, 0),
    (_EARLY, "2026-10-02 Fri 07:55 (7m ago) to 2026-10-02 Fri 11:30 (in 3h)", 1, 0),
    (_EARLY, "see you on 2026-12-25", 0, 1),
], ids=[
    "hkt-stamp-next-day", "hkt-stamp-before", "iso-after-grace", "iso-inside-grace",
    "time-only", "unprojected-render", "user-written-date",
])
def test_leak_scan_marker_grammar_and_zone_edges(at, text, leaks, content):
    counts = _scan(at, {"messages": [{"role": "tool", "content": text}]})
    assert (counts.requests, counts.leaks, counts.content, counts.unavailable) == (
        1, leaks, content, 0,
    )


def test_a_bare_date_gates_only_as_a_time_fields_value():
    body = {"messages": [{"content": json.dumps({"local_date": "2026-10-04"})}],
            "note": "2026-10-04"}
    counts = _scan(_LAST_MINUTE, body)
    assert (counts.field_date, counts.content, counts.leaks) == (1, 1, 1)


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


def test_a_future_date_nora_wrote_earlier_does_not_gate():
    at = datetime(2026, 10, 1, 12, tzinfo=UTC)
    stamp = "2026-10-03 Sat 09:00"
    body = {"messages": [
        {"role": "assistant", "content": "", "tool_calls": [{"function": {
            "name": "graph_commit",
            "arguments": json.dumps({"review_time": "2026-10-03T01:00:00Z"}),
        }}]},
        {"role": "user", "content": f"<intention due=\"{stamp}\">"},
    ]}
    counts = _scan(at, body)
    assert (counts.leaks, counts.own) == (0, 2)
    # The same date arriving with no earlier turn of Nora's still gates.
    assert _scan(at, {"messages": [{"role": "user", "content": stamp}]}).stamp == 1
