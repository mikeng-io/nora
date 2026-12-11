"""The sandbox side of the L1 reflection replay: clearing prior inferred rows, observing a wake."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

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
from nora.memory import WakeClaim, WakeOutcome, recording_clock_projection

WRITE_VERB = "graph_propose"
SERVED_MODEL_HEADER = "x-omniroute-model"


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
    for tally, graph_id in ((CLAIM_SUPPORT, CLAIM_SUPPORT.c.graph_id),
                            (LESSON_TALLY, LESSON_TALLY.c.graph_id)):
        derived |= await _ids(conn, sa.select(graph_id).where(
            tally.c.unit == unit, _among(tally.c.claim_id, claims)))
    await conn.execute(sa.delete(CLAIM_SUPPORT).where(
        CLAIM_SUPPORT.c.unit == unit, _among(CLAIM_SUPPORT.c.claim_id, claims)))
    await conn.execute(sa.delete(LESSON_TALLY).where(
        LESSON_TALLY.c.unit == unit, _among(LESSON_TALLY.c.claim_id, claims)))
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
    await conn.execute(sa.delete(EDGE).where(EDGE.c.unit == unit, _among(EDGE.c.id, edges)))
    await conn.execute(sa.delete(CLAIM).where(CLAIM.c.unit == unit, _among(CLAIM.c.id, claims)))
    await conn.execute(sa.delete(ENTITY).where(
        ENTITY.c.unit == unit, _among(ENTITY.c.id, entities)))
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


class MetricsReader(Protocol):
    def get(self, name: str, **labels: object) -> float: ...


class EvidenceWindow(Protocol):
    """The run's private evidence, read from a point: `RunEvidence` is one."""

    def cursor(self) -> tuple[int, int]: ...

    def since(self, cursor: tuple[int, int]) -> list[dict[str, Any]]: ...


LeakCounter = Callable[[Sequence[Mapping[str, Any]], int], dict[str, int]]


class ReplayWake(Protocol):
    async def run(self, claimed: WakeClaim) -> WakeOutcome: ...


class WakeObserver:
    """Runs a wake under the active run budget and appends its `WakeRecord` to `sink`."""

    def __init__(
        self, wake: ReplayWake, sink: list[WakeRecord], *, metrics: MetricsReader,
        evidence: EvidenceWindow, leaks: LeakCounter,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._wake = wake
        self._sink = sink
        self._leaks = leaks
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
        self._sink.append(WakeRecord(
            pass_id=claimed.pass_id, clock=claimed.claimed.isoformat(),
            items=len(claimed.stimuli), state=outcome.state,
            cause=getattr(outcome, "cause", None), rounds=len(served),
            attempts=budget.requests - spent[0], input_tokens=budget.input_tokens - spent[1],
            output_tokens=budget.output_tokens - spent[2], wall_seconds=wall,
            served_models=tuple(named),
            unserved_rounds=sum(not row.get(SERVED_MODEL_HEADER) for row in served),
            operations={state: int(count - operations[state])
                        for state, count in self._operations().items()},
            leaks=self._leaks(
                self._evidence.since(cursor), int(claimed.claimed.timestamp() * 1000)),
            clock_projection=projection.receipt(),
        ))
        return outcome
