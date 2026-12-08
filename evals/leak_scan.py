"""Count future timestamps in private eval wire evidence."""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from nora.subject.eval_evidence import EvidenceError, read_events

_TIMESTAMP = re.compile(
    r"(?<![\d-])(?P<iso>\d{4}-\d{2}-\d{2}"
    r"(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)?)?)(?![\d-])"
    r"|(?<![\w])(?P<epoch>\d{13})(?![\w])"
)
_LATEST_DATE_ZONE = timezone(timedelta(hours=14))
_GRACE_MS = 60_000


@dataclass
class LeakCounts:
    requests: int = 0
    aware: int = 0
    date: int = 0
    epoch_ms: int = 0
    unavailable: int = 0

    @property
    def leaks(self) -> int:
        return self.aware + self.date + self.epoch_ms


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif type(value) is int:
        yield str(value)


def _count_body(body: dict[str, Any], now_ms: int, counts: LeakCounts) -> None:
    latest_date = datetime.fromtimestamp(now_ms / 1000, _LATEST_DATE_ZONE).date()
    bound = datetime.fromtimestamp((now_ms + _GRACE_MS) / 1000, UTC)
    for value in _strings(body):
        for match in _TIMESTAMP.finditer(value):
            if epoch := match["epoch"]:
                counts.epoch_ms += int(epoch) > now_ms + _GRACE_MS
                continue
            try:
                instant = datetime.fromisoformat(match["iso"])
            except ValueError:
                continue  # A date-shaped identifier may not describe a real instant.
            if instant.tzinfo is None:
                counts.date += date(instant.year, instant.month, instant.day) > latest_date
            else:
                counts.aware += instant > bound


def scan_requests(events: Iterable[Mapping[str, Any]]) -> LeakCounts:
    """Use the latest stimulus or clock advance and wall elapsed time at capture."""
    counts = LeakCounts()
    anchors: dict[tuple[str, str], tuple[int, int]] = {}
    for event in sorted(events, key=lambda row: row["time_ns"]):
        key = (event["run_id"], event["case_id"])
        if event.get("kind") == "case_started":
            anchors.pop(key, None)
        if event.get("kind") in {"stimulus.started", "stimulus.advanced"}:
            anchors[key] = (event["at_ms"], event["time_ns"])
        if event.get("name") != "nora.model.request":
            continue
        counts.requests += 1
        try:
            at_ms, stamp_ns = anchors[key]
            body = json.loads(event["attributes"]["nora.model.request.body"])
            if not isinstance(body, dict):
                raise ValueError("model request must be an object")
            _count_body(body, at_ms + (event["time_ns"] - stamp_ns) // 1_000_000, counts)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            counts.unavailable += 1
    return counts


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence_dir", type=Path)
    args = parser.parse_args(argv)
    try:
        counts = scan_requests(read_events(args.evidence_dir))
    except (EvidenceError, KeyError, TypeError, ValueError):
        counts = LeakCounts(unavailable=1)
    print(json.dumps(asdict(counts), sort_keys=True))
    return int(bool(counts.leaks or counts.unavailable or not counts.requests))


if __name__ == "__main__":
    raise SystemExit(main())
