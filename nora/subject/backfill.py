"""Backfill one unit's stored history through the full Nora (eval subject, bridges stubbed).

Each window marks its stored inputs and runs to completion through `run_window`. Where to
continue is read from the clone; the checkpoint file is a report.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
import tomllib
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.graph_stimuli import REPLAY_ITEM_STIMULI
from nora.domain.run_budget import RunBudget, active_run_budget
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    DEBRIEF_OBLIGATION,
    EDGE,
    ENTITY,
    GRAPH_STIMULUS,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    MEDIA_ITEM,
    NORA_ACT,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import (
    FETCHED_PAGES,
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGE_REACTION,
    MESSAGES,
    PLATFORM_OBSERVATION,
    SOCIAL_ITEM,
)
from nora.subject.eval_evidence import EvidenceError
from nora.subject.window_run import WindowStopped, run_window
from nora.subject.write_clock import BACKFILL_DATABASE

EXIT_DONE, EXIT_FAILED, EXIT_RESUMABLE = 0, 1, 75
#: Window stops a model or gateway outage produces; each is retried after a backoff.
RETRYABLE = frozenset({
    "window wake claim parked", "window debrief obligation parked",
    "window ended with stranded released wake claim", "window ended with failed scheduled review",
})
_INPUTS = (MESSAGES, MEDIA_ITEM, MESSAGE_EDIT, MESSAGE_REACTION, MESSAGE_DELETE,
           PLATFORM_OBSERVATION, SOCIAL_ITEM, FETCHED_PAGES)
#: Every table a wake writes under its pass id.
_PASS_WRITES = (CLAIM, ENTITY, INTENTION, EDGE, NORA_ACT, NORA_PASS_OUTPUT)
_MAX_STEPS, _MAX_WAKES = 20_000, 5_000
#: Her replies are already history: no participation, no proactive heartbeat.
SUBJECT_OVERRIDES = {"participation.enabled": False, "heartbeat.enabled": False}


def _at(table: sa.Table) -> Any:
    return sa.func.coalesce(table.c.occurred_at, table.c.asserted_at)


Grid = tuple[tuple[datetime, datetime], ...]


def windows(since: datetime, until: datetime, size: timedelta) -> Grid:
    """`(since, until]` cut into consecutive windows of `size`; the last one ends at `until`."""
    out: list[tuple[datetime, datetime]] = []
    start = since
    while start < until:
        out.append((start, min(start + size, until)))
        start += size
    return tuple(out)


async def census(engine: AsyncEngine, unit: str) -> dict[date, dict[str, int]]:
    """Stored input rows per UTC day and source; a sizing count, read without a model."""
    days: dict[date, dict[str, int]] = {}
    async with engine.connect() as conn:
        for table in _INPUTS:
            day = sa.func.date(sa.func.timezone("UTC", _at(table)))
            rows = await conn.execute(
                sa.select(day, sa.func.count()).where(table.c.unit == unit).group_by(day))
            for at, count in rows:
                days.setdefault(at, {})[table.name] = int(count)
    return dict(sorted(days.items()))


async def first_input(engine: AsyncEngine, unit: str) -> datetime | None:
    async with engine.connect() as conn:
        found = [await conn.scalar(sa.select(sa.func.min(_at(t))).where(t.c.unit == unit))
                 for t in _INPUTS]
    return min((at for at in found if at is not None), default=None)


async def resume(engine: AsyncEngine, unit: str, grid: Grid) -> tuple[int, datetime]:
    """The window to re-enter and the semantic instant to start at, read from the clone.

    The window is the one holding the latest marked input stimulus (the first when none
    is marked); the clock starts there, or after the unit's latest wake claim.
    """
    s, c = GRAPH_STIMULUS.c, GRAPH_STIMULUS_CLAIM.c
    async with engine.connect() as conn:
        frontier = await conn.scalar(sa.select(sa.func.max(s.eligible_at)).where(
            s.unit == unit, s.kind.in_(REPLAY_ITEM_STIMULI),
            s.eligible_at > grid[0][0], s.eligible_at <= grid[-1][1],
        ))
        claimed = await conn.scalar(sa.select(sa.func.max(c.claimed)).where(
            c.unit == unit, c.claimant == "wake"))
    index = next((i for i, (lo, hi) in enumerate(grid)
                  if frontier is not None and lo < frontier <= hi), 0)
    start = grid[index][0]
    return index, start if claimed is None else max(start, claimed)


@dataclass(frozen=True, slots=True)
class Recovered:
    closed: int
    released: int
    unparked: int


async def recover(engine: AsyncEngine, unit: str, now: datetime) -> Recovered:
    """Close a dead process's claimed wake if it wrote under its pass, else release it.

    Parked wakes and debriefs are released for another attempt; the caller bounds how often.
    """
    c, d = GRAPH_STIMULUS_CLAIM.c, DEBRIEF_OBLIGATION.c
    closed = released = 0
    async with engine.begin() as conn:
        passes = (await conn.scalars(sa.select(c.pass_id).distinct().where(
            c.unit == unit, c.claimant == "wake", c.state == "claimed"))).all()
        for pass_id in passes:
            wrote = await conn.scalar(sa.select(sa.or_(*(
                sa.exists().where(t.c.unit == unit, t.c["pass"] == pass_id) for t in _PASS_WRITES
            ))))
            await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
                c.unit == unit, c.claimant == "wake", c.pass_id == pass_id, c.state == "claimed",
            ).values(state="closed" if wrote else "released", settled=now))
            closed, released = closed + bool(wrote), released + (not wrote)
        unparked = (await conn.execute(sa.update(GRAPH_STIMULUS_CLAIM).where(
            c.unit == unit, c.claimant == "wake", c.state == "parked",
        ).values(state="released", attempts=0, settled=now))).rowcount
        unparked += (await conn.execute(sa.update(DEBRIEF_OBLIGATION).where(
            d.unit == unit, d.state == "parked",
        ).values(state="pending", attempts=0))).rowcount
    return Recovered(closed, released, unparked)


@asynccontextmanager
async def unit_lock(engine: AsyncEngine, unit: str) -> AsyncIterator[None]:
    """One backfill process per unit per clone; a second start refuses instead of racing."""
    key = sa.func.hashtextextended(f"nora_backfill:{unit}", 0)
    async with engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        if not await conn.scalar(sa.select(sa.func.pg_try_advisory_lock(key))):
            raise EvidenceError("another backfill holds this unit")
        try:
            yield
        finally:
            await conn.scalar(sa.select(sa.func.pg_advisory_unlock(key)))


def _iso(value: Any) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value)


class Checkpoints:
    """Append-only JSON lines: what each window did. A report; resume never reads it."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path

    def write(self, event: str, **fields: Any) -> None:
        line = json.dumps({"event": event, "at": datetime.now(UTC), **fields},
                          default=_iso, sort_keys=True)
        with self.path.open("a", encoding="utf-8") as out:
            out.write(line + "\n")
            out.flush()
            os.fsync(out.fileno())


@dataclass(frozen=True, slots=True)
class Walk:
    grid: Grid
    start: int
    max_windows: int | None = None
    window_timeout: float = 6 * 3600.0
    retries: int = 3
    backoff_seconds: float = 60.0


Mark = Callable[[datetime, datetime], Awaitable[Mapping[str, int]]]


async def _pause(seconds: float, stop: Callable[[], bool],
                 sleep: Callable[[float], Awaitable[None]]) -> None:
    waited = 0.0
    while waited < seconds and not stop():
        await sleep(min(1.0, seconds - waited))
        waited += 1.0


def _spent(usage: Callable[[], tuple[int, int, int]], before: tuple[int, int, int],
           ) -> dict[str, int]:
    delta = [now - then for now, then in zip(usage(), before, strict=True)]
    return dict(zip(("requests", "input_tokens", "output_tokens"), delta, strict=True))


async def walk(
    driver: Any, clock: Any, plan: Walk, *, mark: Mark, log: Checkpoints,
    stop: Callable[[], bool], usage: Callable[[], tuple[int, int, int]],
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> int:
    """Run `plan.grid` from `plan.start`; return the process exit code."""
    engine, unit = driver.engine, driver.subject.unit
    recovered = await recover(engine, unit, clock())
    log.write("start", unit=unit, window=plan.grid[plan.start], recovered=asdict(recovered))
    for ran, (since, until) in enumerate(plan.grid[plan.start:]):
        if plan.max_windows is not None and ran >= plan.max_windows:
            log.write("paused", unit=unit, reason="max_windows", next=since)
            return EXIT_DONE
        before, attempt = usage(), 0
        spent = partial(_spent, usage, before)
        while True:
            try:
                with clock.held():
                    marked = await mark(since, until)
                run = await run_window(
                    driver, clock, since=since, until=until,
                    advance=lambda at, _rule: clock.advance_to(at),
                    timeout_seconds=plan.window_timeout, max_steps=_MAX_STEPS,
                    max_wakes=_MAX_WAKES, stop=stop,
                )
            except WindowStopped:
                log.write("stopped", unit=unit, since=since, until=until, reason="signal",
                          **spent())
                return EXIT_DONE
            except EvidenceError as exc:
                reason = str(exc)
                if reason in RETRYABLE and attempt < plan.retries and not stop():
                    attempt += 1
                    log.write("retry", unit=unit, since=since, until=until, reason=reason,
                              attempt=attempt)
                    await _pause(plan.backoff_seconds * 2 ** (attempt - 1), stop, sleep)
                    await recover(engine, unit, clock())
                    continue
                retryable = reason in RETRYABLE
                log.write("stopped" if retryable else "failed", unit=unit, since=since,
                          until=until, reason=reason, **spent())
                return EXIT_RESUMABLE if retryable else EXIT_FAILED
            log.write("closed", unit=unit, since=since, until=until, marked=dict(marked),
                      wakes=len(run.wakes), pass_ids=[w.pass_id for w in run.wakes],
                      states=sorted({w.state for w in run.wakes}), **spent())
            break
    log.write("done", unit=unit)
    return EXIT_DONE


def _require_clone(url: str) -> None:
    if not BACKFILL_DATABASE.fullmatch(make_url(url).database or ""):
        raise SystemExit("refusing: the database must be a backfill clone (nora_backfill_*)")


def _instant(value: str) -> datetime:
    at = datetime.fromisoformat(value)
    if at.utcoffset() is None:
        raise argparse.ArgumentTypeError("an instant needs a UTC offset")
    return at


def _room(policy: Path, unit: str, given: str | None) -> tuple[str, str]:
    if given:
        platform, _, conversation = given.partition(":")
        return platform, conversation
    from nora.policy import load_policy

    rooms = sorted((c.platform, c.primary_id) for c in load_policy(policy).rooms()
                   if c.unit == unit)
    if not rooms:
        raise SystemExit(f"policy names no room in unit {unit!r}")
    return rooms[0]


async def _census(url: str, unit: str) -> int:
    engine = create_sql_engine(url)
    try:
        days = await census(engine, unit)
    finally:
        await engine.dispose()
    for day, sources in days.items():
        print(day.isoformat(), sum(sources.values()),
              " ".join(f"{name}={count}" for name, count in sorted(sources.items())))
    print("days", len(days), "rows", sum(sum(s.values()) for s in days.values()))
    return EXIT_DONE


async def _run(args: argparse.Namespace) -> int:
    from nora.subject.bridge_stubs import BridgeStubs, discord_channels, stub_services
    from nora.subject.embedder_dependency import EmbedderDependency
    from nora.subject.environment import IsolatedServices
    from nora.subject.journey import JourneyDriver
    from nora.subject.model_gateway import ModelGateway, subject_model_names
    from nora.subject.obtain import (
        SubjectSpec,
        build_config,
        moving_semantic_clock,
        obtain,
        read_eval_model_config,
        subject_identity_backend,
    )
    from nora.subject.sandbox_registration import require_file_identity
    from nora.subject.window_mark import mark_window
    from nora.subject.write_clock import prepare_backfill_write_clock

    url = args.database_url
    _require_clone(url)
    if args.census:
        return await _census(url, args.unit)
    engine = create_sql_engine(url)
    try:
        since = args.since or await first_input(engine, args.unit)
        if since is None:
            raise SystemExit(f"unit {args.unit!r} has no stored input")
        if args.since is None:
            since = since.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        grid = windows(since, args.until, timedelta(hours=args.window_hours))
        if not grid:
            raise SystemExit("nothing to run: until is not after since")
        start, begin = await resume(engine, args.unit, grid)
    finally:
        await engine.dispose()
    await prepare_backfill_write_clock(url)

    model = tomllib.loads(args.config.read_text(encoding="utf-8"))["llm"]["model"]
    cfg = read_eval_model_config(args.config, model)
    upstream, models = subject_model_names(cfg)
    bridge = BridgeStubs({}, {}, discord_channels())
    spec = SubjectSpec(
        database_url=url, workdir=args.state / f"subject-{args.unit}", config=args.config,
        identity=args.identity.read_text(encoding="utf-8"),
        policy=args.policy.read_text(encoding="utf-8"),
        room=_room(args.policy, args.unit, args.room),
        overrides={**SUBJECT_OVERRIDES, "obs.metrics.port": 0, **bridge.overrides()},
    )
    require_file_identity(subject_identity_backend(spec))
    apps: dict[str, Any] = {}
    stub_services(build_config(replace(spec, environment=IsolatedServices(
        database_url=url, applications={}))), bridge, apps)
    environment = IsolatedServices(
        database_url=url, applications=apps, redis=True, promote_denials=True,
        model_gateway=ModelGateway(upstream, frozenset(models)),
        embedder=EmbedderDependency.configured(cfg.memory.index, live=True))
    bridge.environment = environment
    budget = RunBudget(max_requests=args.max_requests, max_output_tokens=args.max_output_tokens)
    active_run_budget.set(budget)
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stopping.set)
    log = Checkpoints(args.state / f"{args.unit}.jsonl")
    async with environment:
        clock = moving_semantic_clock(begin)
        subject = await obtain(replace(
            spec, environment=environment, start=None, semantic_clock=clock))
        if subject.unit != args.unit:
            raise SystemExit(f"room resolves to unit {subject.unit!r}, not {args.unit!r}")
        driver = JourneyDriver(subject)
        bridge.wire_actions(driver.runtime, driver.semantic_now_ms, {})
        async with driver, unit_lock(driver.engine, args.unit):
            return await walk(
                driver, clock,
                Walk(grid, start, args.max_windows, args.window_timeout_hours * 3600,
                     args.retries, args.backoff_seconds),
                mark=lambda lo, hi: _counts(mark_window(driver.engine, subject,
                                                        since=lo, until=hi)),
                log=log, stop=stopping.is_set,
                usage=lambda: (budget.requests, budget.input_tokens, budget.output_tokens),
            )


async def _counts(marked: Awaitable[Any]) -> Mapping[str, int]:
    return (await marked).counts


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m nora.subject.backfill", description=__doc__)
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--policy", type=Path, required=True)
    p.add_argument("--identity", type=Path, required=True)
    p.add_argument("--database-url", default=os.environ.get("NORA_BACKFILL_DATABASE_URL", ""))
    p.add_argument("--unit", required=True)
    p.add_argument("--room", help="platform:conversation_id; default: the unit's first policy room")
    p.add_argument("--since", type=_instant)
    p.add_argument("--until", type=_instant)
    p.add_argument("--state", type=Path, default=Path("~/.local/state/nora/backfill").expanduser())
    p.add_argument("--window-hours", type=float, default=24.0)
    p.add_argument("--max-windows", type=int)
    p.add_argument("--census", action="store_true", help="print input rows per day; no model")
    p.add_argument("--max-requests", type=int, default=1_000_000)
    p.add_argument("--max-output-tokens", type=int, default=1_000_000_000)
    p.add_argument("--window-timeout-hours", type=float, default=6.0)
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--backoff-seconds", type=float, default=60.0)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if not args.census and args.until is None:
        raise SystemExit("--until is required unless --census")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
