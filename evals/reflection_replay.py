"""The L1 reflection replay's shell: the approved plan, the sandbox's starting state, the receipt.

The loop's fail-closed stops, embedding and resume come later; a wake runs through `ObservedWake`.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from evals.approvals import require_approval
from evals.judge_lock import file_digest
from evals.leak_scan import scan_requests
from evals.plan import Plan, SourceCut, read_source_cut
from nora.agent.replay_capture import served_identities
from nora.domain.run_budget import RunBudgetError, active_run_budget
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    CLAIM_SUPPORT,
    EDGE,
    ENTITY,
    GRAPH_SEARCH,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    LESSON_TALLY,
    REGISTRY,
)
from nora.memory.domain.clock_projection import recording_clock_projection
from nora.memory.domain.wake import WakeClaim, WakeOutcome
from nora.obs.metrics import Metrics

WRITE_VERB = "graph_propose"
SERVED_MODEL_HEADER = "x-omniroute-model"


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


def _among(column: sa.ColumnElement[Any], ids: Iterable[str]) -> sa.ColumnElement[bool]:
    return column == sa.any_(sa.bindparam(None, sorted(ids), type_=pg.ARRAY(sa.Text)))


async def _ids(conn: AsyncConnection, statement: sa.Executable) -> set[str]:
    return set((await conn.execute(statement)).scalars())


async def clear_prior_inferred(
    conn: AsyncConnection, unit: str, *, source_database: str,
) -> dict[str, int]:
    """Delete the unit's inferred rows with their edges, search rows and registry entries."""
    if await conn.scalar(sa.select(sa.func.current_database())) == source_database:
        raise ValueError("the source database is never cleared")
    inferred = {table: await _ids(conn, sa.select(table.c.id).where(
        table.c.unit == unit, table.c.basis == "inferred")) for table in (ENTITY, CLAIM, EDGE)}
    claims, entities, edges = inferred[CLAIM], inferred[ENTITY], inferred[EDGE]
    cleared = claims | entities | edges
    while cleared:  # An edge of a cleared row goes with it, whatever its basis, and so on.
        touching = await _ids(conn, sa.select(EDGE.c.id).where(EDGE.c.unit == unit, sa.or_(
            _among(EDGE.c.src_id, cleared), _among(EDGE.c.dst_id, cleared))))
        if touching <= edges:
            break
        edges |= touching
        cleared |= touching
    counts = {"entities": len(entities), "claims": len(claims), "edges": len(edges)}
    derived: set[str] = set()
    for table in (CLAIM_SUPPORT, LESSON_TALLY):
        derived |= await _ids(conn, sa.delete(table).where(
            table.c.unit == unit, _among(table.c.claim_id, claims)).returning(table.c.graph_id))
    stimulus = sa.select(GRAPH_STIMULUS.c.kind, GRAPH_STIMULUS.c.graph_id,
                         GRAPH_STIMULUS.c.occurrence).where(
        GRAPH_STIMULUS.c.unit == unit, sa.or_(
            _among(GRAPH_STIMULUS.c.graph_id, cleared),
            _among(GRAPH_STIMULUS.c.revision_id, cleared)))
    claimed = GRAPH_STIMULUS_CLAIM.c
    await conn.execute(sa.delete(GRAPH_STIMULUS_CLAIM).where(
        claimed.unit == unit, sa.tuple_(claimed.kind, claimed.graph_id, claimed.occurrence).in_(
            stimulus)))
    counts["stimuli"] = (await conn.execute(sa.delete(GRAPH_STIMULUS).where(
        GRAPH_STIMULUS.c.unit == unit, sa.tuple_(
            GRAPH_STIMULUS.c.kind, GRAPH_STIMULUS.c.graph_id,
            GRAPH_STIMULUS.c.occurrence).in_(stimulus)))).rowcount
    counts["search_rows"] = (await conn.execute(sa.delete(GRAPH_SEARCH).where(
        GRAPH_SEARCH.c.unit == unit,
        _among(GRAPH_SEARCH.c.graph_id, cleared | derived)))).rowcount
    for table, ids in ((EDGE, edges), (CLAIM, claims), (ENTITY, entities)):
        await conn.execute(sa.delete(table).where(table.c.unit == unit, _among(table.c.id, ids)))
    counts["registry_entries"] = (await conn.execute(sa.delete(REGISTRY).where(
        REGISTRY.c.unit == unit, _among(REGISTRY.c.id, cleared | derived)))).rowcount
    counts["derived_rows"] = len(derived)
    return counts


@dataclass(frozen=True, slots=True)
class WakeRecord:
    """What one closed or failed wake cost and withheld, read back from the run's own seams."""

    pass_id: str
    clock: str
    items: int
    state: str
    cause: str | None
    rounds: int
    attempts: int
    input_tokens: int
    output_tokens: int
    wall_seconds: float
    served_models: tuple[str, ...]
    unserved_rounds: int
    operations: Mapping[str, int]
    leaks: Mapping[str, int]
    clock_projection: Mapping[str, int]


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


class EvidenceWindow(Protocol):
    """The run's private evidence, read from a point: `RunEvidence` is one."""

    def cursor(self) -> tuple[int, int]: ...

    def since(self, cursor: tuple[int, int]) -> list[dict[str, Any]]: ...


class ReplayWake(Protocol):
    async def run(self, claimed: WakeClaim) -> WakeOutcome: ...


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


class ObservedWake:
    """Runs a wake under the active run budget and appends its `WakeRecord` to the receipt."""

    def __init__(
        self, wake: ReplayWake, receipt: ReflectionReceipt, *, metrics: Metrics,
        evidence: EvidenceWindow, monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._wake = wake
        self._receipt = receipt
        self._metrics = metrics
        self._evidence = evidence
        self._monotonic = monotonic

    def _operations(self) -> dict[str, float]:
        return {state: self._metrics.get("nora_tool_calls_total", tool=WRITE_VERB, status=status)
                for state, status in (("admitted", "ok"), ("refused", "refused"),
                                      ("unavailable", "unavailable"))}

    async def run(self, claimed: WakeClaim) -> WakeOutcome:
        budget = active_run_budget.get()
        if budget is None:
            raise RunBudgetError("a reflection wake runs under a run budget")
        spent = (budget.requests, budget.input_tokens, budget.output_tokens)
        operations, cursor, started = self._operations(), self._evidence.cursor(), self._monotonic()
        with served_identities() as served, recording_clock_projection() as projection:
            outcome = await self._wake.run(claimed)
        wall = self._monotonic() - started
        named = sorted({str(row[SERVED_MODEL_HEADER]) for row in served
                        if row.get(SERVED_MODEL_HEADER)})
        self._receipt.wakes.append(WakeRecord(
            pass_id=claimed.pass_id, clock=claimed.claimed.isoformat(),
            items=len(claimed.stimuli), state=outcome.state,
            cause=getattr(outcome, "cause", None), rounds=len(served),
            attempts=budget.requests - spent[0], input_tokens=budget.input_tokens - spent[1],
            output_tokens=budget.output_tokens - spent[2], wall_seconds=wall,
            served_models=tuple(named),
            unserved_rounds=sum(not row.get(SERVED_MODEL_HEADER) for row in served),
            operations={state: int(count - operations[state])
                        for state, count in self._operations().items()},
            leaks=_leaks_at(self._evidence.since(cursor), int(claimed.claimed.timestamp() * 1000)),
            clock_projection=projection.receipt(),
        ))
        return outcome
