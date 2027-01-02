"""Count future timestamps in private eval wire evidence, by a closed marker grammar.

Metadata, which gates: ISO with an offset (its zone), the prompt stamp (render zone), epoch ms
and bare dates as a time field's value. Other date-shaped text is content (UTC+14), counted
and never gating; time-only text is not a marker. The grace past the clock is 60 s."""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from nora.subject.eval_evidence import EvidenceError, read_events

_MARKER = re.compile(
    r"(?<![\w-])(?P<date>\d{4}-\d{2}-\d{2})(?:"
    r"(?P<stamp> (?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) (?P<hm>\d{2}:\d{2}))"
    r"|(?P<time>[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)(?P<zone>Z|[+-]\d{2}(?::?\d{2})?)?"
    r")?(?![\w-]|:\d)"
    r"|(?<![\w])(?P<epoch>\d{13})(?![\w])"
)
#: The generated histories are of Hong Kong.
RENDER_ZONE = ZoneInfo("Asia/Hong_Kong")
_LATEST_DATE_ZONE = timezone(timedelta(hours=14))
_GRACE_MS = 60_000


@dataclass
class LeakCounts:
    requests: int = 0
    #: Metadata markers after the clock, by form: each one gates.
    iso: int = 0
    stamp: int = 0
    epoch_ms: int = 0
    field_date: int = 0
    #: Date-shaped text someone wrote, after the latest possible day: never gates.
    content: int = 0
    #: A future date Nora herself wrote in an earlier turn of the case: never gates.
    own: int = 0
    unavailable: int = 0

    @property
    def leaks(self) -> int:
        return self.iso + self.stamp + self.epoch_ms + self.field_date


def _time_field(key: str | None) -> bool:
    return key is not None and (
        key in ("ts", "date") or key.endswith(("_ms", "_ts", "_at", "_date"))
    )


def _strings(value: Any, key: str | None = None) -> Iterator[tuple[str, str | None]]:
    """Each string and integer leaf with the field it is the value of; JSON text is opened."""
    if isinstance(value, str):
        if value[:1] in "{[":
            try:
                yield from _strings(json.loads(value), key)
                return
            except ValueError:
                pass
        yield value, key
    elif isinstance(value, dict):
        for name, item in value.items():
            yield name, None
            yield from _strings(item, str(name))
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item, key)
    elif type(value) is int:
        yield str(value), key


def _own_dates(body: dict[str, Any]) -> set[str]:
    """Dates in Nora's own earlier turns: what she wrote is known to her when it comes back."""
    return {
        match["date"]
        for message in body.get("messages", ()) if isinstance(message, dict)
        and message.get("role") == "assistant"
        for value, _ in _strings(message) for match in _MARKER.finditer(value) if match["date"]
    }


def _count_body(
    body: dict[str, Any], now_ms: int, counts: LeakCounts, zone: tzinfo = RENDER_ZONE,
    own: frozenset[str] = frozenset(),
) -> None:
    latest_date = datetime.fromtimestamp(now_ms / 1000, _LATEST_DATE_ZONE).date()
    bound = datetime.fromtimestamp((now_ms + _GRACE_MS) / 1000, UTC)
    for value, key in _strings(body):
        field = _time_field(key)
        for match in _MARKER.finditer(value):
            try:
                if epoch := match["epoch"]:
                    future = int(epoch) > now_ms + _GRACE_MS
                    if field:
                        counts.epoch_ms += future
                    else:
                        counts.content += future
                    continue
                day = datetime.strptime(match["date"], "%Y-%m-%d").date()
                if match["stamp"]:
                    moment = datetime.combine(day, time.fromisoformat(match["hm"]), zone)
                    future = moment > bound
                    counts.own += future and match["date"] in own
                    counts.stamp += future and match["date"] not in own
                elif match["zone"]:
                    future = datetime.fromisoformat(match[0]) > bound
                    counts.own += future and match["date"] in own
                    counts.iso += future and match["date"] not in own
                elif match["time"] is None and field and match[0] == value.strip():
                    counts.field_date += datetime.combine(day, time(), zone) > bound
                else:
                    counts.content += day > latest_date
            except ValueError:
                continue  # A date-shaped identifier may not describe a real instant.


def scan_requests(events: Iterable[Mapping[str, Any]]) -> LeakCounts:
    """Use the latest stimulus or clock advance and wall elapsed time at capture."""
    counts = LeakCounts()
    anchors: dict[tuple[str, str], tuple[int, int]] = {}
    written: dict[tuple[str, str], set[str]] = {}
    for event in sorted(events, key=lambda row: row["time_ns"]):
        key = (event["run_id"], event["case_id"])
        if event.get("kind") == "case_started":
            anchors.pop(key, None)
            written.pop(key, None)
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
            own = written.setdefault(key, set())
            own |= _own_dates(body)
            _count_body(body, at_ms + (event["time_ns"] - stamp_ns) // 1_000_000, counts,
                        own=frozenset(own))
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
