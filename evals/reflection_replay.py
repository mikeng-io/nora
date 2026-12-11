"""The L1 reflection replay's shell: the approved plan, the sandbox's starting state, the receipt.

The loop's fail-closed stops, embedding and resume come later; a wake runs through `ObservedWake`.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from evals.approvals import require_approval
from evals.judge_lock import file_digest
from evals.leak_scan import scan_requests
from evals.plan import Plan, SourceCut, read_source_cut
from nora.subject.reflection_sandbox import (
    EvidenceWindow,
    ReplayWake,
    WakeObserver,
    WakeRecord,
)
from nora.subject.reflection_sandbox import clear_prior_inferred as clear_prior_inferred
from nora.subject.reflection_sandbox import (
    require_no_receipted_inputs as require_no_receipted_inputs,
)


async def verified_plan(
    data: bytes, *, source_url: str, key: Path,
    read_cut: Callable[[str], Awaitable[SourceCut]] = read_source_cut,
    approvals_path: Path | None = None,
) -> Plan:
    """`run`'s first step: the plan as approved, with its cut and key unchanged since."""
    require_approval("plan", hashlib.sha256(data).hexdigest(), path=approvals_path)
    plan = Plan.read(data)
    if plan.reflection is None:
        raise ValueError("not a reflection plan")
    if await read_cut(source_url) != plan.source_cut:
        raise ValueError("source cut changed since approval")
    if file_digest(key) != plan.reflection.key_digest:
        raise ValueError("key changed since approval")
    return plan


@dataclass(slots=True)
class ReflectionReceipt:
    """The run's private record: its plan, its starting state, its apply times, each wake."""

    plan_digest: str
    starting_state: dict[str, int] | None = None
    apply_times: dict[str, Any] = field(
        default_factory=lambda: {"status": "unknown", "cause": "apply_times_not_recorded"})
    wakes: list[WakeRecord] = field(default_factory=list)

    def take_apply_times(self, events: Sequence[Mapping[str, Any]]) -> None:
        """Read the run's `apply_times` evidence: recorded once by the sandbox draw, or UNKNOWN."""
        recorded = [event["tables"] for event in events if event.get("kind") == "apply_times"]
        if len(recorded) == 1:
            self.apply_times = {"status": "ok", "tables": recorded[0]}
        else:
            self.apply_times = {"status": "unknown", "cause": "apply_times_not_recorded_once"}

    def totals(self) -> dict[str, int | float]:
        keys = ("rounds", "attempts", "input_tokens", "output_tokens", "wall_seconds")
        totals: dict[str, int | float] = {key: sum(getattr(w, key) for w in self.wakes)
                                          for key in keys}
        totals["closed_wakes"] = sum(w.state == "closed" for w in self.wakes)
        return totals

    def canonical(self) -> bytes:
        body = asdict(self) | {"totals": self.totals()}
        return (json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
                + "\n").encode()


def _leaks_at(events: Sequence[Mapping[str, Any]], clock_ms: int) -> dict[str, int]:
    """Count a wake's request leaks against its clock, not against wall time since it began."""
    anchored: list[Mapping[str, Any]] = []
    for event in events:
        if event.get("name") == "nora.model.request":
            anchored.append({"kind": "stimulus.advanced", "run_id": event["run_id"],
                             "case_id": event["case_id"], "at_ms": clock_ms,
                             "time_ns": event["time_ns"] - 1})
        anchored.append(event)
    return asdict(scan_requests(anchored))


class ObservedWake(WakeObserver):
    """A wake observed into a `ReflectionReceipt`, its leaks counted by the eval leak scan."""

    def __init__(
        self, wake: ReplayWake, receipt: ReflectionReceipt, *,
        evidence: EvidenceWindow, monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(wake, receipt.wakes, evidence=evidence,
                         leaks=_leaks_at, monotonic=monotonic)
