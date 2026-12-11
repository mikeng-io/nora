"""The sandbox side of the L1 reflection replay: clearing prior inferred rows, observing a wake."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.agent.replay_capture import served_identities
from nora.domain.run_budget import RunBudgetError, active_run_budget
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    CLAIM_SUPPORT,
    DISPUTE,
    EDGE,
    ENTITY,
    GRAPH_SEARCH,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    LESSON_TALLY,
    REGISTRY,
    WATCH_RESULT,
)
from nora.infra.sql.graph_replay_schema import GRAPH_REPLAY_RECEIPT, GRAPH_REPLAY_RECEIPT_INPUT
from nora.memory import (
    WakeClaim,
    WakeOutcome,
    recording_clock_projection,
    recording_operations,
)

SERVED_MODEL_HEADER = "x-omniroute-model"


def _among(column: sa.ColumnElement[Any], ids: Iterable[str]) -> sa.ColumnElement[bool]:
    return column == sa.any_(sa.bindparam(None, sorted(ids), type_=pg.ARRAY(sa.Text)))


async def _ids(conn: AsyncConnection, statement: sa.Executable) -> set[str]:
    return set((await conn.execute(statement)).scalars())


async def _dependents(
    conn: AsyncConnection, unit: str, claims: set[str], edges: set[str],
) -> dict[str, set[str]]:
    """The graph ids of rows whose foreign key names a cleared claim or edge, by kind."""
    out: dict[str, set[str]] = {}
    for kind, table, column, ids in (
        ("tallies", CLAIM_SUPPORT, CLAIM_SUPPORT.c.claim_id, claims),
        ("lessons", LESSON_TALLY, LESSON_TALLY.c.claim_id, claims),
        ("disputes", DISPUTE, DISPUTE.c.claim_id, claims),
        ("watch_results", WATCH_RESULT, WATCH_RESULT.c.watch_edge, edges),
    ):
        out[kind] = await _ids(conn, sa.select(table.c.graph_id).where(
            table.c.unit == unit, _among(column, ids)))
    return out


async def clear_prior_inferred(
    conn: AsyncConnection, unit: str, *, source_database: str,
) -> dict[str, int]:
    """Delete the unit's inferred rows with their edges, dependents, search rows and registry."""
    if await conn.scalar(sa.select(sa.func.current_database())) == source_database:
        raise ValueError("the source database is never cleared")
    inferred = {table: await _ids(conn, sa.select(table.c.id).where(
        table.c.unit == unit, table.c.basis == "inferred")) for table in (ENTITY, CLAIM, EDGE)}
    claims, entities, edges = inferred[CLAIM], inferred[ENTITY], inferred[EDGE]
    cleared = claims | entities | edges
    while True:  # An edge of a cleared row or dependent goes with it, whatever its basis.
        dependents = await _dependents(conn, unit, claims, edges)
        derived = set().union(*dependents.values())
        touching = await _ids(conn, sa.select(EDGE.c.id).where(EDGE.c.unit == unit, sa.or_(
            _among(EDGE.c.src_id, cleared | derived), _among(EDGE.c.dst_id, cleared | derived))))
        if touching <= edges:
            break
        edges |= touching
        cleared |= touching
    counts = {"entities": len(entities), "claims": len(claims), "edges": len(edges),
              "derived_rows": len(dependents["tallies"] | dependents["lessons"]),
              "disputes": len(dependents["disputes"]),
              "watch_results": len(dependents["watch_results"])}
    everything = cleared | derived
    await conn.execute(sa.delete(CLAIM_SUPPORT).where(
        CLAIM_SUPPORT.c.unit == unit, _among(CLAIM_SUPPORT.c.claim_id, claims)))
    await conn.execute(sa.delete(LESSON_TALLY).where(
        LESSON_TALLY.c.unit == unit, _among(LESSON_TALLY.c.claim_id, claims)))
    await conn.execute(sa.delete(DISPUTE).where(
        DISPUTE.c.unit == unit, _among(DISPUTE.c.claim_id, claims)))
    await conn.execute(sa.delete(WATCH_RESULT).where(
        WATCH_RESULT.c.unit == unit, _among(WATCH_RESULT.c.watch_edge, edges)))
    stimulus = sa.select(GRAPH_STIMULUS.c.kind, GRAPH_STIMULUS.c.graph_id,
                         GRAPH_STIMULUS.c.occurrence).where(
        GRAPH_STIMULUS.c.unit == unit, sa.or_(
            _among(GRAPH_STIMULUS.c.graph_id, everything),
            _among(GRAPH_STIMULUS.c.revision_id, everything)))
    claimed = GRAPH_STIMULUS_CLAIM.c
    await conn.execute(sa.delete(GRAPH_STIMULUS_CLAIM).where(
        claimed.unit == unit, sa.tuple_(claimed.kind, claimed.graph_id, claimed.occurrence).in_(
            stimulus)))
    counts["stimuli"] = (await conn.execute(sa.delete(GRAPH_STIMULUS).where(
        GRAPH_STIMULUS.c.unit == unit, sa.tuple_(
            GRAPH_STIMULUS.c.kind, GRAPH_STIMULUS.c.graph_id,
            GRAPH_STIMULUS.c.occurrence).in_(stimulus)))).rowcount
    counts["search_rows"] = (await conn.execute(sa.delete(GRAPH_SEARCH).where(
        GRAPH_SEARCH.c.unit == unit, _among(GRAPH_SEARCH.c.graph_id, everything)))).rowcount
    await conn.execute(sa.delete(EDGE).where(EDGE.c.unit == unit, _among(EDGE.c.id, edges)))
    await conn.execute(sa.delete(CLAIM).where(CLAIM.c.unit == unit, _among(CLAIM.c.id, claims)))
    await conn.execute(sa.delete(ENTITY).where(
        ENTITY.c.unit == unit, _among(ENTITY.c.id, entities)))
    counts["registry_entries"] = (await conn.execute(sa.delete(REGISTRY).where(
        REGISTRY.c.unit == unit, _among(REGISTRY.c.id, everything)))).rowcount
    return counts


async def require_no_receipted_inputs(
    conn: AsyncConnection, unit: str, since: datetime,
) -> None:
    """Refuse a sandbox holding replay receipts at or after the slice start."""
    receipt, member = GRAPH_REPLAY_RECEIPT.c, GRAPH_REPLAY_RECEIPT_INPUT.c
    overlapping = sa.and_(receipt.unit == unit, receipt.clock >= since)
    receipts = await conn.scalar(sa.select(sa.func.count()).where(overlapping))
    inputs = await conn.scalar(sa.select(sa.func.count()).select_from(
        GRAPH_REPLAY_RECEIPT_INPUT.join(GRAPH_REPLAY_RECEIPT, sa.and_(
            member.unit == receipt.unit, member.pass_id == receipt.pass_id))).where(overlapping))
    if receipts:
        raise ValueError(
            f"sandbox_has_replay_receipts: {receipts} receipts, {inputs} inputs; "
            "a receipted input is neither pending nor unavailable")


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
        self, wake: ReplayWake, sink: list[WakeRecord], *,
        evidence: EvidenceWindow, leaks: LeakCounter,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._wake = wake
        self._sink = sink
        self._leaks = leaks
        self._evidence = evidence
        self._monotonic = monotonic

    async def run(self, claimed: WakeClaim) -> WakeOutcome:
        budget = active_run_budget.get()
        if budget is None:
            raise RunBudgetError("a reflection wake runs under a run budget")
        spent = (budget.requests, budget.input_tokens, budget.output_tokens)
        cursor, started = self._evidence.cursor(), self._monotonic()
        with (served_identities() as served, recording_clock_projection() as projection,
              recording_operations() as operations):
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
            operations=operations.receipt(),
            leaks=self._leaks(
                self._evidence.since(cursor), int(claimed.claimed.timestamp() * 1000)),
            clock_projection=projection.receipt(),
        ))
        return outcome
