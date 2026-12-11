"""The L1 reflection replay: the approved plan, the stages that run it, its receipt.

A stage replays through `GraphReplay`, so a closed batch is receipted once and a resumed stage
runs only the rest. A wake that stops the run does so typed: ERROR (cap, egress) or UNKNOWN
(metadata leak, unavailable call, embedder down), never PASS.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from evals.approvals import _checkout_local, require_approval
from evals.judge_lock import file_digest
from evals.leak_scan import scan_requests
from evals.plan import Plan, SourceCut, read_source_cut
from nora.app.graph_replay import GraphReplay, ReplayReport, ReplayStore
from nora.domain.run_budget import RunBudget, active_run_budget
from nora.subject.reflection_sandbox import (
    EmbedderDownError,
    EmbedIncompleteError,
    EvidenceWindow,
    ReceiptCountError,
    ReplayWake,
    StoppingWake,
    WakeObserver,
    WakeRecord,
    clear_prior_inferred,
    graph_digest,
    require_disposable_clone,
    require_no_receipted_inputs,
    sandbox_digest,
)

#: The most a stage's mean attempts per wake may project the whole replay to (plan §5).
CALL_GATE = 2_000
STAGES = ("spike", "stage", "rest")
RECEIPT = "reflection-receipt.json"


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
    starting_digest: str | None = None
    apply_times: dict[str, Any] = field(
        default_factory=lambda: {"status": "unknown", "cause": "apply_times_not_recorded"})
    wakes: list[WakeRecord] = field(default_factory=list)
    stages: dict[str, dict[str, Any]] = field(default_factory=dict)
    gates: list[dict[str, Any]] = field(default_factory=list)
    stops: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def read(cls, data: bytes) -> ReflectionReceipt:
        body = json.loads(data)
        wakes = [WakeRecord(**(row | {
            "served_models": tuple(row["served_models"]),
            "shown": None if row.get("shown") is None else tuple(row["shown"])}))
                 for row in body.pop("wakes")]
        body.pop("totals")
        return cls(**body, wakes=wakes)

    def stage_wakes(self, stage: str) -> list[WakeRecord]:
        info = self.stages.get(stage)
        return [] if info is None else self.wakes[info["first"]:info["first"] + info["wakes"]]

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
    counts = scan_requests(anchored)
    return asdict(counts) | {"leaks": counts.leaks}


class ObservedWake(WakeObserver):
    """A wake observed into a `ReflectionReceipt`, its leaks counted by the eval leak scan."""

    def __init__(
        self, wake: ReplayWake, receipt: ReflectionReceipt, *,
        evidence: EvidenceWindow, monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(wake, receipt.wakes, evidence=evidence,
                         leaks=_leaks_at, monotonic=monotonic)


class PrivateRun:
    """The run's evidence directory: owner-only, outside every checkout, its files 0600."""

    def __init__(self, root: Path) -> None:
        root = root.expanduser()
        if _checkout_local(root / RECEIPT):
            raise ValueError("reflection evidence inside a checkout is refused")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("reflection evidence directory must be owned and private")
        self.path = root

    def read(self, name: str) -> bytes | None:
        try:
            info = (self.path / name).lstat()
        except FileNotFoundError:
            return None
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError(f"{name} is not a private regular file")
        return (self.path / name).read_bytes()

    def write(self, name: str, data: bytes) -> None:
        temporary = self.path / f".{name}.tmp"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, self.path / name)


class GateRefusedError(ValueError):
    """`run` refused a stage before any model call: the gate before it did not pass."""


def spend_gate(receipt: ReflectionReceipt, stage: str, w_inspect: int) -> dict[str, Any]:
    """W_inspect x the stage's attempts per closed wake, stopped wakes' spend included."""
    wakes = receipt.stage_wakes(stage)
    attempts = sorted(w.attempts for w in wakes if w.state == "closed")
    spent = sum(w.attempts for w in wakes)
    mean = spent / len(attempts) if attempts else None
    projected = None if mean is None else w_inspect * mean
    decision = "proceed" if projected is not None and projected <= CALL_GATE else "refuse"
    return {
        "after": stage, "w_inspect": w_inspect, "closed_wakes": len(attempts),
        "attempts": spent, "a_bar": mean, "projected_calls": projected,
        "p95_attempts": attempts[max(0, math.ceil(0.95 * len(attempts)) - 1)] if attempts else None,
        "limit": CALL_GATE, "decision": decision,
        "reason": "no_closed_wakes" if mean is None else (
            "within_gate" if decision == "proceed" else "over_gate"),
    }


def _may_start(receipt: ReflectionReceipt, stage: str) -> None:
    """A stage starts only after the stage before it completed and its gate said proceed."""
    index = STAGES.index(stage)
    if index == 0:
        return
    before = STAGES[index - 1]
    gate = next((g for g in receipt.gates if g["after"] == before), None)
    if receipt.stages.get(before, {}).get("status") != "complete" or gate is None:
        raise GateRefusedError(f"{stage} needs a completed {before} and its spend gate")
    if gate["decision"] != "proceed":
        raise GateRefusedError(
            f"{stage} refused: after {before}, {gate['w_inspect']} wakes x "
            f"{gate['a_bar']} attempts = {gate['projected_calls']} > {gate['limit']}"
            if gate["projected_calls"] is not None else
            f"{stage} refused: {before} closed no wake, so its mean attempts are unknown")


def _remaining_budget(plan: Plan, receipt: ReflectionReceipt) -> RunBudget:
    """The plan's caps less what earlier stages spent: the cap bounds the whole run."""
    spent = receipt.totals()
    requests = plan.budget.max_requests - int(spent["attempts"])
    output = plan.budget.max_output_tokens - int(spent["output_tokens"])
    if requests <= 0 or output <= 0:
        raise GateRefusedError("the plan's call or output cap is already spent")
    return RunBudget(max_requests=requests, max_output_tokens=output, output_reserve=4000)


@dataclass(frozen=True, slots=True)
class ReflectionWorld:
    """What a run is composed from: the sandbox, the replay, and the seams a wake is checked by."""

    engine: AsyncEngine
    source_database: str
    store: ReplayStore
    wake: ReplayWake
    batch_max: int
    room: str
    evidence: EvidenceWindow
    check: Callable[[], None]
    embed: Callable[[bool], Awaitable[None]]
    apply_times: Sequence[Mapping[str, Any]] = ()


@dataclass(frozen=True, slots=True)
class StageReport:
    """What a stage did, as counts: never a row's content."""

    stage: str
    verdict: str
    closed: int
    stop: Mapping[str, Any] | None
    gate: Mapping[str, Any] | None


async def prepare_sandbox(plan: Plan, receipt: ReflectionReceipt, world: ReflectionWorld) -> None:
    """The first stage's guards, before any model call: a clone, cleared, with no receipts."""
    assert plan.reflection is not None
    async with world.engine.begin() as conn:
        await require_disposable_clone(conn, source_database=world.source_database)
        receipt.starting_state = await clear_prior_inferred(
            conn, plan.reflection.unit, source_database=world.source_database)
        await require_no_receipted_inputs(
            conn, plan.reflection.unit, datetime.fromisoformat(plan.reflection.since))
        receipt.starting_digest = await graph_digest(conn, plan.reflection.unit)
    receipt.take_apply_times(world.apply_times)


class ResumeRefusedError(ValueError):
    """A resumed run refused before any model call: the sandbox is not as the receipt says."""


async def verify_resume(
    plan: Plan, stage: str, receipt: ReflectionReceipt, world: ReflectionWorld,
    persist: Callable[[], None],
) -> None:
    """Prove the sandbox is as the receipt left it, then embed what a closed wake still owes."""
    assert plan.reflection is not None
    unit = plan.reflection.unit

    def refuse(cause: str, detail: str) -> ResumeRefusedError:
        receipt.stops.append({"stage": stage, "verdict": "UNKNOWN", "cause": cause,
                              "detail": detail, "pass_id": None, "also": ()})
        persist()
        return ResumeRefusedError(f"{cause}: {detail}")

    closed = [w for w in receipt.wakes if w.state == "closed"]
    async with world.engine.connect() as conn:
        try:
            await require_no_receipted_inputs(
                conn, unit, datetime.fromisoformat(plan.reflection.since), allowed=len(closed))
        except ReceiptCountError as exc:
            raise refuse("receipt_mismatch", f"{len(closed)} closed wakes in the private "
                         f"receipt, {exc.receipts} receipts in the database") from None
        current = await graph_digest(conn, unit)
    last = closed[-1].graph_digest if closed else receipt.starting_digest
    if current != last:
        raise refuse("sandbox_has_unreceipted_writes",
                     "inferred rows differ from the last receipted wake; start a fresh clone")
    if any(w.cause == EmbedIncompleteError.cause for w in closed):
        raise refuse(EmbedIncompleteError.cause,
                     "the embedder failed rows of a receipted wake; start a fresh clone")
    if any(not w.embedded for w in closed):
        try:
            await world.embed(True)
        except Exception as exc:
            # Each wake gets one resume drain: a second failure leaves the embed state unknown.
            receipt.wakes = [
                replace(w, cause=EmbedIncompleteError.cause)
                if w.state == "closed" and not w.embedded else w for w in receipt.wakes]
            persist()
            if not isinstance(exc, (EmbedderDownError, EmbedIncompleteError)):
                raise
            raise refuse(exc.cause, f"{exc}; a wake gets one resume drain") from None
        receipt.wakes = [replace(w, embedded=True, cause=None) if w.state == "closed" else w
                         for w in receipt.wakes]
        persist()


def _stage_status(
    report: ReplayReport, stopping: StoppingWake,
) -> tuple[str, dict[str, Any] | None]:
    if stopping.stop is not None:
        return stopping.stop.verdict, asdict(stopping.stop)
    if report.failed == "unavailable_inputs":
        return "UNKNOWN", {"verdict": "UNKNOWN", "cause": "unavailable_inputs",
                           "detail": json.dumps(report.coverage.unavailable_inputs,
                                                sort_keys=True), "pass_id": None, "also": ()}
    if report.failed is not None:
        return "ERROR", {"verdict": "ERROR", "cause": report.failed, "detail": report.failed,
                         "pass_id": None, "also": ()}
    return "complete", None


async def run_stage(
    plan: Plan, stage: str, *, world: ReflectionWorld, run: PrivateRun,
    monotonic: Callable[[], float] = time.monotonic,
) -> StageReport:
    """Replay one stage of an approved plan; every refusal here comes before a model call."""
    assert plan.reflection is not None
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    digest = hashlib.sha256(plan.canonical()).hexdigest()
    stored = run.read(RECEIPT)
    receipt = ReflectionReceipt.read(stored) if stored is not None else ReflectionReceipt(digest)
    if receipt.plan_digest != digest:
        raise ValueError("the run directory holds another plan's receipt")
    _may_start(receipt, stage)
    budget = _remaining_budget(plan, receipt)
    persist = lambda: run.write(RECEIPT, receipt.canonical())  # noqa: E731
    if receipt.starting_state is None:
        await prepare_sandbox(plan, receipt, world)
    else:  # a resumed sandbox keeps what earlier wakes wrote, and is proved to hold only that
        await verify_resume(plan, stage, receipt, world, persist)
    info = receipt.stages.setdefault(stage, {"first": len(receipt.wakes), "wakes": 0})
    info["status"] = "running"
    persist()
    observed = ObservedWake(world.wake, receipt, evidence=world.evidence, monotonic=monotonic)
    unit = plan.reflection.unit
    stopping = StoppingWake(
        observed, receipt.wakes, check=world.check, embed=world.embed,
        digest=lambda: sandbox_digest(world.engine, unit), persist=persist)
    replay = GraphReplay(
        world.store, world.batch_max,
        since=datetime.fromisoformat(plan.reflection.since), room=world.room)
    token = active_run_budget.set(budget)
    try:
        report = await replay.run(
            plan.reflection.unit, plan.reflection.stage_end(stage), stopping)
    finally:
        active_run_budget.reset(token)
    verdict, stop = _stage_status(report, stopping)
    info["wakes"] = len(receipt.wakes) - info["first"]
    info["status"] = "complete" if stop is None else "stopped"
    gate = None
    if stop is not None:
        receipt.stops.append({"stage": stage, "closed_wakes": report.closed, **stop})
    elif stage != "rest":
        gate = spend_gate(receipt, stage, plan.reflection.wakes)
        receipt.gates = [g for g in receipt.gates if g["after"] != stage] + [gate]
    persist()
    result = StageReport(stage, verdict, report.closed, stop, gate)
    run.write(f"reflection-report-{stage}.json",
              json.dumps(asdict(result), sort_keys=True).encode() + b"\n")
    return result
