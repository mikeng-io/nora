"""The sandbox side of the L1 reflection replay: clearing prior inferred rows, observing a wake,
embedding what a wake wrote."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, Protocol

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from nora.agent.replay_capture import served_identities
from nora.domain.run_budget import RunBudgetError, active_run_budget
from nora.infra.sql import create_sql_engine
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
from nora.infra.sql.embed_schedule import EMBED_BACKOFF_CAP_MS
from nora.infra.sql.graph_replay_schema import GRAPH_REPLAY_RECEIPT, GRAPH_REPLAY_RECEIPT_INPUT
from nora.memory import (
    WakeClaim,
    WakeFailed,
    WakeOutcome,
    recording_clock_projection,
    recording_operations,
    recording_shown,
)
from nora.subject.environment import BoundaryEvidenceError
from nora.subject.eval_evidence import EvidenceError
from nora.subject.sandbox import _maintenance
from nora.subject.sandbox_index import GraphIndexRefusedError, _embed_owed
from nora.subject.sandbox_trial import is_disposable_clone

SERVED_MODEL_HEADER = "x-omniroute-model"


def _among(column: sa.ColumnElement[Any], ids: Iterable[str]) -> sa.ColumnElement[bool]:
    return column == sa.any_(sa.bindparam(None, sorted(ids), type_=pg.ARRAY(sa.Text)))


async def _ids(conn: AsyncConnection, statement: sa.Executable) -> set[str]:
    return set((await conn.execute(statement)).scalars())


async def _inferred(conn: AsyncConnection, unit: str) -> dict[sa.Table, set[str]]:
    """The ids of the unit's inferred entities, claims and edges, by table."""
    return {table: await _ids(conn, sa.select(table.c.id).where(
        table.c.unit == unit, table.c.basis == "inferred")) for table in (ENTITY, CLAIM, EDGE)}


async def replay_row_ids(engine: AsyncEngine, unit: str) -> dict[str, set[str]]:
    """The ids of the unit's inferred entities, claims and edges, by table name.

    After `clear_prior_inferred` every one of them is a row the replay wrote."""
    async with engine.connect() as conn:
        inferred = await _inferred(conn, unit)
    return {table.name: ids for table, ids in inferred.items()}


async def graph_digest(conn: AsyncConnection, unit: str) -> str:
    """A digest of which inferred rows the unit holds: what a replay's wakes have written."""
    inferred = await _inferred(conn, unit)
    rows = sorted((table.name, row_id) for table, ids in inferred.items() for row_id in ids)
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


async def sandbox_digest(engine: AsyncEngine, unit: str) -> str:
    async with engine.connect() as conn:
        return await graph_digest(conn, unit)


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


async def require_disposable_clone(conn: AsyncConnection, *, source_database: str) -> None:
    """Refuse the source database and any database this harness did not create as a clone."""
    database = await conn.scalar(sa.select(sa.func.current_database()))
    if database == source_database:
        raise ValueError("the source database is never cleared")
    if not is_disposable_clone(database or ""):
        raise ValueError("inferred rows are cleared only on a disposable eval clone")


async def create_disposable_clone(source_url: str, template: str) -> str:
    """Clone `template` into a disposable database beside `source_url` and keep it on exit."""
    source_database = make_url(source_url).database
    if not source_database:
        raise ValueError("source URL must name a database")
    name = f"{source_database[:47]}_sb_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(_maintenance(source_url), isolation_level="AUTOCOMMIT")
    quote = admin.dialect.identifier_preparer.quote_identifier
    try:
        async with admin.connect() as conn:
            await conn.execute(sa.text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :t AND pid <> pg_backend_pid()"
            ), {"t": template})
            await conn.execute(sa.text(
                f"CREATE DATABASE {quote(name)} TEMPLATE {quote(template)} STRATEGY = FILE_COPY"
            ))
    except DBAPIError as exc:
        raise EvidenceError(f"disposable clone creation failed ({type(exc).__name__})") from None
    finally:
        await admin.dispose()
    return name


def require_disposable_clone_name(name: str, *, source_url: str | None = None) -> None:
    """Refuse any database name that is not a disposable eval clone."""
    if not is_disposable_clone(name):
        raise ValueError(f"{name!r} is not a disposable eval clone")
    if source_url is not None and name == (make_url(source_url).database or ""):
        raise ValueError("the source database is never dropped")


async def drop_disposable_clone(source_url: str, name: str) -> None:
    """Drop `name` beside `source_url`, refusing anything that is not a disposable clone."""
    require_disposable_clone_name(name, source_url=source_url)
    admin = create_async_engine(_maintenance(source_url), isolation_level="AUTOCOMMIT")
    quote = admin.dialect.identifier_preparer.quote_identifier
    try:
        async with admin.connect() as conn:
            await conn.execute(sa.text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :t AND pid <> pg_backend_pid()"
            ), {"t": name})
            await conn.execute(sa.text(f"DROP DATABASE IF EXISTS {quote(name)}"))
    except DBAPIError as exc:
        raise EvidenceError(f"disposable clone drop failed ({type(exc).__name__})") from None
    finally:
        await admin.dispose()


async def clear_prior_inferred(
    conn: AsyncConnection, unit: str, *, source_database: str,
) -> dict[str, int]:
    """Delete the unit's inferred rows with their edges, dependents, search rows and registry."""
    await require_disposable_clone(conn, source_database=source_database)
    inferred = await _inferred(conn, unit)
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


def sandbox_engine(url: str) -> AsyncEngine:
    """A connection pool to the sandbox clone, for the replay's guards and its embedding."""
    return create_sql_engine(url)


class EmbedderDownError(RuntimeError):
    """The embedder could not serve the wake's new search rows."""

    cause = "embedder_unavailable"


class EmbedIncompleteError(RuntimeError):
    """The embedder failed on a row itself: not resumable, the clone's index is incomplete."""

    cause = "embed_incomplete"


async def embed_new_rows(
    engine: AsyncEngine, embedder_url: str, model_id: str, *, after_outage: bool = False,
) -> None:
    """Embed the rows still owed with the production worker; the embedder's own refusals count.

    After an outage the clock moves past the retry back-off, so no failed row is skipped."""
    now = time.time() + (EMBED_BACKOFF_CAP_MS / 1000 + 1 if after_outage else 0)
    try:
        refused = await _embed_owed(engine, embedder_url, model_id, now=now)
    except GraphIndexRefusedError as exc:
        raise EmbedderDownError(str(exc)) from None
    if refused:
        raise EmbedIncompleteError(f"the embedder failed {refused} search rows")


class ReceiptCountError(ValueError):
    """The sandbox holds another number of replay receipts than the run's own record says."""

    def __init__(self, receipts: int, inputs: int) -> None:
        super().__init__(
            f"sandbox_has_replay_receipts: {receipts} receipts, {inputs} inputs; "
            "a receipted input is neither pending nor unavailable")
        self.receipts = receipts


async def require_no_receipted_inputs(
    conn: AsyncConnection, unit: str, since: datetime, *, allowed: int = 0,
) -> None:
    """Refuse a sandbox with other than `allowed` replay receipts at or after the slice start.

    A fresh sandbox allows none; a resumed one allows exactly its own closed wakes."""
    receipt, member = GRAPH_REPLAY_RECEIPT.c, GRAPH_REPLAY_RECEIPT_INPUT.c
    overlapping = sa.and_(receipt.unit == unit, receipt.clock >= since)
    receipts = await conn.scalar(sa.select(sa.func.count()).where(overlapping))
    inputs = await conn.scalar(sa.select(sa.func.count()).select_from(
        GRAPH_REPLAY_RECEIPT_INPUT.join(GRAPH_REPLAY_RECEIPT, sa.and_(
            member.unit == receipt.unit, member.pass_id == receipt.pass_id))).where(overlapping))
    if receipts != allowed:
        raise ReceiptCountError(receipts, inputs)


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
    #: Whether the wake's new search rows were embedded, and the inferred rows the unit held
    #: once it closed: a resume proves the sandbox is as the last receipted wake left it.
    embedded: bool = False
    graph_digest: str | None = None
    #: The graph ids the pass had been shown when it closed; None when none was recorded.
    shown: tuple[str, ...] | None = None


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
              recording_operations() as operations, recording_shown() as shown):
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
            shown=tuple(sorted(frozenset().union(*shown))) if shown else None,
        ))
        return outcome


#: The run budget's refusals that mean "the plan's cap was reached", not "a call went wrong".
_CAP_REASONS = (
    "run budget: model requests", "run budget: input size", "run budget: reserved output",
    "run budget: output tokens", "run budget: input tokens", "run budget: active-time cap",
    "run budget: measured total-token cutoff",
)
_LEAK_COUNTS = ("leaks", "unavailable")


@dataclass(frozen=True, slots=True)
class WakeStop:
    """Why a wake stopped the run: ERROR when the run itself failed, UNKNOWN when it cannot say."""

    verdict: Literal["ERROR", "UNKNOWN"]
    cause: str
    detail: str
    pass_id: str
    also: tuple[str, ...] = ()


def _causes(
    record: WakeRecord, outcome: WakeOutcome, budget: Any, indeterminate_before: int,
    check: Callable[[], None],
) -> list[tuple[Literal["ERROR", "UNKNOWN"], str, str]]:
    """Every reason this wake invalidates the run, most decisive first."""
    causes: list[tuple[Literal["ERROR", "UNKNOWN"], str, str]] = []
    try:
        check()
    except BoundaryEvidenceError as exc:
        causes.append(("ERROR", "egress", "; ".join(exc.boundary_causes)))
    if record.leaks.get("leaks"):
        causes.append(("UNKNOWN", "metadata_leak",
                       f"{record.leaks['leaks']} metadata markers after the clock"))
    if record.leaks.get("unavailable"):
        causes.append(("UNKNOWN", "leak_scan_unavailable",
                       f"{record.leaks['unavailable']} requests could not be scanned"))
    spent = budget.spent
    if spent is not None and spent.startswith(_CAP_REASONS):
        causes.append(("ERROR", "cap", spent))
    elif spent is not None:
        causes.append(("UNKNOWN", "unavailable_call", spent))
    elif budget.indeterminate_attempts > indeterminate_before:
        causes.append(("UNKNOWN", "unavailable_call",
                       "a model call failed before its usage was read"))
    if outcome.state == "failed":
        causes.append(("ERROR", "wake_failed", str(getattr(outcome, "cause", None))))
    return causes


class StoppingWake:
    """Runs an observed wake, embeds its rows and stops the run, typed, on any failure.

    A closed wake is persisted before `GraphReplay` receipts it, even if its embedding failed."""

    def __init__(
        self, observed: WakeObserver, sink: list[WakeRecord], *,
        check: Callable[[], None], embed: Callable[[bool], Awaitable[None]],
        digest: Callable[[], Awaitable[str]], persist: Callable[[], None],
    ) -> None:
        self._observed = observed
        self._sink = sink
        self._check = check
        self._embed = embed
        self._digest = digest
        self._persist = persist
        self.stop: WakeStop | None = None

    async def run(self, claimed: WakeClaim) -> WakeOutcome:
        if self.stop is not None:
            return WakeFailed("error")
        budget = active_run_budget.get()
        if budget is None:
            raise RunBudgetError("a reflection wake runs under a run budget")
        before = budget.indeterminate_attempts
        outcome = await self._observed.run(claimed)
        causes = _causes(self._sink[-1], outcome, budget, before, self._check)
        if causes:
            verdict, cause, detail = causes[0]
            self.stop = WakeStop(verdict, cause, detail, claimed.pass_id,
                                 tuple(name for _, name, _ in causes[1:]))
            self._sink[-1] = replace(self._sink[-1], state=verdict.lower(), cause=cause)
            self._persist()
            return WakeFailed("error")
        failure: EmbedderDownError | EmbedIncompleteError | None = None
        try:
            await self._embed(False)
        except (EmbedderDownError, EmbedIncompleteError) as exc:
            failure = exc
        self._sink[-1] = replace(
            self._sink[-1], embedded=failure is None,
            cause=None if failure is None else failure.cause, graph_digest=await self._digest())
        self._persist()
        if failure is not None:
            self.stop = WakeStop("UNKNOWN", failure.cause, str(failure), claimed.pass_id)
        return outcome
