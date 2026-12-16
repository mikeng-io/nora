"""Backfill units' stored history through the full Nora (eval subject, bridges stubbed).

Units share a clone and run one at a time. Each window marks its stored inputs and runs to
completion through `run_window`; cursors and partial wakes are read from the clone per unit.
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
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.run_budget import RunBudget, active_run_budget
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS_CLAIM, MEDIA_ITEM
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
from nora.subject import backfill_state as state
from nora.subject.eval_evidence import EvidenceError
from nora.subject.window_run import WindowFailedError, WindowStopped, run_window
from nora.subject.write_clock import BACKFILL_DATABASE

EXIT_DONE, EXIT_FAILED, EXIT_PARTIAL, EXIT_RESUMABLE = 0, 1, 3, 75
#: Window stops a model or gateway outage produces; each is retried after a backoff.
RETRYABLE = frozenset({"window wake claim parked", "window debrief obligation parked"})
#: A retry due after the window's last tick: the next window runs it; the final one cannot.
CARRIED = frozenset({
    "window ended with stranded released wake claim", "window ended with failed scheduled review",
})
_INPUTS = (MESSAGES, MEDIA_ITEM, MESSAGE_EDIT, MESSAGE_REACTION, MESSAGE_DELETE,
           PLATFORM_OBSERVATION, SOCIAL_ITEM, FETCHED_PAGES)
_MAX_STEPS, _MAX_WAKES = 20_000, 5_000
#: Her replies are already history: no proactive heartbeat.
SUBJECT_OVERRIDES = {"heartbeat.enabled": False}

Grid = tuple[tuple[datetime, datetime], ...]


def _at(table: sa.Table) -> Any:
    return sa.func.coalesce(table.c.occurred_at, table.c.asserted_at)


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


async def first_message(engine: AsyncEngine, unit: str) -> datetime | None:
    """The default start: the unit's first message. Older inputs (social items) get no wake."""
    async with engine.connect() as conn:
        return await conn.scalar(sa.select(sa.func.min(_at(MESSAGES))).where(
            MESSAGES.c.unit == unit))


async def run_start(engine: AsyncEngine, unit: str, since: datetime | None) -> datetime:
    """`--since`, else the start the clone's cursor was written for, else the first message's
    UTC midnight. Windows are `(since, until]`, so a first message stamped exactly at midnight
    starts 1 µs earlier: timestamps are whole microseconds, so the day before stays out."""
    if since is not None:
        return since
    if (saved := await state.saved_since(engine, unit)) is not None:
        return saved
    if (first := await first_message(engine, unit)) is None:
        raise SystemExit(f"unit {unit!r} has no stored message; pass --since")
    midnight = first.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return min(midnight, first - timedelta(microseconds=1))


@asynccontextmanager
async def clone_lock(engine: AsyncEngine) -> AsyncIterator[None]:
    """One backfill process per clone, taken before the app starts; a second start refuses."""
    key = sa.func.hashtextextended("nora_backfill", 0)
    async with engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        if not await conn.scalar(sa.select(sa.func.pg_try_advisory_lock(key))):
            raise EvidenceError("another backfill holds this clone")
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

    def note(self, event: str, **fields: Any) -> None:
        line = json.dumps({"event": event, "at": datetime.now(UTC), **fields},
                          default=_iso, sort_keys=True)
        with self.path.open("a", encoding="utf-8") as out:
            out.write(line + "\n")
            out.flush()
            os.fsync(out.fileno())


@dataclass(frozen=True, slots=True)
class Walk:
    since: datetime
    grid: Grid
    max_windows: int | None = None
    window_timeout: float = 6 * 3600.0
    retries: int = 3
    backoff_seconds: float = 60.0
    accept: tuple[str, ...] = ()
    rerun: tuple[str, ...] = ()


Mark = Callable[[datetime, datetime], Awaitable[Mapping[str, int]]]


async def _pause(seconds: float, stop: Callable[[], bool],
                 sleep: Callable[[float], Awaitable[None]]) -> None:
    waited = 0.0
    while waited < seconds and not stop():
        await sleep(min(1.0, seconds - waited))
        waited += 1.0


@dataclass(frozen=True, slots=True)
class _Spent:
    usage: Callable[[], tuple[int, int, int]]
    before: tuple[int, int, int]

    def __call__(self) -> dict[str, int]:
        delta = [now - then for now, then in zip(self.usage(), self.before, strict=True)]
        return dict(zip(("requests", "input_tokens", "output_tokens"), delta, strict=True))


async def _partial_stop(engine: AsyncEngine, unit: str, log: Checkpoints, **fields: Any) -> int:
    open_ = await state.unresolved(engine, unit)
    log.note("partial", unit=unit, partial=open_, **fields,
              next="pass --accept-partial <pass> or --rerun-partial <pass> to continue")
    return EXIT_PARTIAL


async def _stopped(engine: AsyncEngine, unit: str, log: Checkpoints, **fields: Any) -> int:
    """A signal stop: 0 unless a wake that wrote is waiting on a ruling, then 3."""
    if await state.unresolved(engine, unit):
        return await _partial_stop(engine, unit, log, reason="signal", **fields)
    log.note("stopped", unit=unit, reason="signal", **fields)
    return EXIT_DONE


async def finalize(engine: AsyncEngine, unit: str, at: datetime) -> int:
    """Run `state.finalize` at the cutover unless a wake that wrote is waiting on a ruling."""
    await state.recover(engine, unit, at)
    if open_ := await state.unresolved(engine, unit):
        print(json.dumps({"partial": open_}, default=_iso))
        return EXIT_PARTIAL
    print(json.dumps(await state.finalize(engine, unit, at)))
    return EXIT_DONE


async def walk(
    driver: Any, clock: Any, plan: Walk, *, mark: Mark, log: Checkpoints,
    stop: Callable[[], bool], usage: Callable[[], tuple[int, int, int]],
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> int:
    """Run `plan.grid`, advancing the clone's cursor; return the process exit code.

    A wake that wrote and then failed or died stops the run until the operator rules on it.
    """
    engine, unit = driver.engine, driver.subject.unit
    recovered = await state.recover(engine, unit, clock())
    ruled = await state.resolve(engine, unit, accept=plan.accept, rerun=plan.rerun, now=clock())
    log.note("start", unit=unit, window=plan.grid[0] if plan.grid else None,
              recovered=asdict(recovered), ruled=ruled)
    if await state.unresolved(engine, unit):
        return await _partial_stop(engine, unit, log)
    for ran, (since, until) in enumerate(plan.grid):
        if plan.max_windows is not None and ran >= plan.max_windows:
            log.note("paused", unit=unit, reason="max_windows", next=since)
            return EXIT_DONE
        final = (since, until) == plan.grid[-1]
        spent, attempt, carried = _Spent(usage, usage()), 0, None
        marked: Mapping[str, int] = {}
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
                wakes = [w.pass_id for w in run.wakes]
            except WindowStopped:
                return await _stopped(engine, unit, log, since=since, until=until, **spent())
            except EvidenceError as exc:
                reason = exc.reason if isinstance(exc, WindowFailedError) else str(exc)
                if await state.unresolved(engine, unit):
                    return await _partial_stop(engine, unit, log, since=since, until=until,
                                               reason=reason, detail=str(exc), **spent())
                if reason in CARRIED and not final:
                    carried, wakes = reason, await _window_passes(engine, unit, since, until)
                elif reason in RETRYABLE and attempt < plan.retries and not stop():
                    attempt += 1
                    log.note("retry", unit=unit, since=since, until=until, reason=reason,
                              attempt=attempt)
                    await _pause(plan.backoff_seconds * 2 ** (attempt - 1), stop, sleep)
                    await state.recover(engine, unit, clock())
                    continue
                else:
                    resumable = reason in RETRYABLE or reason in CARRIED
                    log.note("stopped" if resumable else "failed", unit=unit, since=since,
                              until=until, reason=reason, detail=str(exc), final=final,
                              **spent())
                    return EXIT_RESUMABLE if resumable else EXIT_FAILED
            await state.close_window(engine, unit, plan.since, until)
            log.note("closed", unit=unit, since=since, until=until, marked=dict(marked),
                      wakes=len(wakes), pass_ids=wakes, carried=carried, **spent())
            break
        if stop():
            return await _stopped(engine, unit, log, until=until)
    log.note("done", unit=unit, partial=await state.partials(engine, unit))
    return EXIT_DONE


async def _window_passes(
    engine: AsyncEngine, unit: str, since: datetime, until: datetime,
) -> list[str]:
    c = GRAPH_STIMULUS_CLAIM.c
    first = sa.func.min(c.claimed)
    async with engine.connect() as conn:
        rows = await conn.scalars(sa.select(c.pass_id).where(
            c.unit == unit, c.claimant == "wake").group_by(c.pass_id)
            .having(sa.and_(first > since, first <= until)).order_by(first))
        return list(rows)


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
    from nora.subject.write_clock import prepare_backfill_write_clock

    url = args.database_url
    _require_clone(url)
    if args.census:
        for unit in args.unit:
            await _census(url, unit)
        return EXIT_DONE
    engine = create_sql_engine(url)
    try:
        async with clone_lock(engine):
            await prepare_backfill_write_clock(url)
            await state.ensure_state(engine)
            rulings = await _rulings(engine, args)
            stopping = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, stopping.set)
            budget = RunBudget(max_requests=args.max_requests,
                               max_output_tokens=args.max_output_tokens)
            active_run_budget.set(budget)
            for unit in args.unit:
                # Switch only over settled state: no other unit mid-wake or awaiting a ruling.
                if others := await state.unsettled_units(engine, unit):
                    raise SystemExit(f"refusing {unit!r}: unit(s) {others} stopped mid-wake or "
                                     "wait on a partial ruling; resume them first")
                if args.finalize_at is not None:
                    code = await finalize(engine, unit, args.finalize_at)
                else:
                    code = await _compose_and_walk(
                        args, unit, rulings.get(unit, ((), ())), url, engine, stopping, budget)
                if code != EXIT_DONE or stopping.is_set():
                    return code
            return EXIT_DONE
    finally:
        await engine.dispose()


async def _rulings(
    engine: AsyncEngine, args: argparse.Namespace,
) -> dict[str, tuple[tuple[str, ...], tuple[str, ...]]]:
    """Each `--accept-partial`/`--rerun-partial` pass under the unit whose partial it is."""
    owner = {p["pass_id"]: unit for unit in args.unit
             for p in await state.unresolved(engine, unit)}
    if unknown := [p for p in (*args.accept_partial, *args.rerun_partial) if p not in owner]:
        raise SystemExit(f"no unresolved partial wake {unknown} in units {args.unit}")
    return {unit: (tuple(p for p in args.accept_partial if owner[p] == unit),
                   tuple(p for p in args.rerun_partial if owner[p] == unit))
            for unit in args.unit}


async def _compose_and_walk(
    args: argparse.Namespace, unit: str, rulings: tuple[tuple[str, ...], tuple[str, ...]],
    url: str, engine: AsyncEngine, stopping: asyncio.Event, budget: RunBudget,
) -> int:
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

    since = await run_start(engine, unit, args.since)
    boundary, begin = await state.resume_at(engine, unit, since)
    await state.require_no_future_debriefs(engine, unit, begin)
    grid = windows(boundary, args.until, timedelta(hours=args.window_hours))

    model = tomllib.loads(args.config.read_text(encoding="utf-8"))["llm"]["model"]
    cfg = read_eval_model_config(args.config, model)
    upstream, models = subject_model_names(cfg)
    bridge = BridgeStubs({}, {}, discord_channels())
    spec = SubjectSpec(
        database_url=url, workdir=args.state / f"subject-{unit}", config=args.config,
        identity=args.identity.read_text(encoding="utf-8"),
        policy=args.policy.read_text(encoding="utf-8"),
        room=_room(args.policy, unit, args.room),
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
    log = Checkpoints(args.state / f"{unit}.jsonl")
    async with environment:
        clock = moving_semantic_clock(begin)
        subject = await obtain(replace(
            spec, environment=environment, start=None, semantic_clock=clock))
        if subject.unit != unit:
            raise SystemExit(f"room resolves to unit {subject.unit!r}, not {unit!r}")
        driver = JourneyDriver(subject, driven=True)
        poller = subject.deps.wake_poller
        if poller is None:
            raise SystemExit("the subject composed no wake poller")
        poller.wrap_store(lambda store: state.PartialSettle(store, driver.engine))
        bridge.wire_actions(driver.runtime, driver.semantic_now_ms, {})
        async with driver:
            return await walk(
                driver, clock,
                Walk(since, grid, args.max_windows, args.window_timeout_hours * 3600,
                     args.retries, args.backoff_seconds, *rulings),
                mark=lambda lo, hi: _counts(mark_window(driver.engine, subject,
                                                        since=lo, until=hi)),
                log=log, stop=stopping.is_set,
                usage=lambda: (budget.requests, budget.input_tokens, budget.output_tokens),
            )


async def _counts(marked: Awaitable[Any]) -> Mapping[str, int]:
    return (await marked).counts


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m nora.subject.backfill", description=__doc__)
    p.add_argument("--config", type=Path)
    p.add_argument("--policy", type=Path)
    p.add_argument("--identity", type=Path)
    p.add_argument("--database-url", default=os.environ.get("NORA_BACKFILL_DATABASE_URL", ""))
    p.add_argument("--unit", action="append", required=True,
                   help="repeat to run several units in turn in this clone")
    p.add_argument("--room", help="platform:conversation_id with one --unit; "
                   "default: the unit's first policy room")
    p.add_argument("--since", type=_instant,
                   help="default: the start this clone was resumed from, else the UTC day of "
                   "the unit's first message")
    p.add_argument("--until", type=_instant)
    p.add_argument("--state", type=Path, default=Path("~/.local/state/nora/backfill").expanduser())
    p.add_argument("--window-hours", type=float, default=24.0)
    p.add_argument("--max-windows", type=int)
    p.add_argument("--census", action="store_true", help="print input rows per day; no model")
    p.add_argument("--finalize-at", type=_instant,
                   help="cutover instant: settle reminders due before it as history")
    p.add_argument("--accept-partial", action="append", default=[], metavar="PASS",
                   help="close a partial wake as it stands and continue")
    p.add_argument("--rerun-partial", action="append", default=[], metavar="PASS",
                   help="release a partial wake's stimuli to run again and continue")
    p.add_argument("--max-requests", type=int, default=1_000_000)
    p.add_argument("--max-output-tokens", type=int, default=1_000_000_000)
    p.add_argument("--window-timeout-hours", type=float, default=6.0)
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--backoff-seconds", type=float, default=60.0)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    walking = not args.census and args.finalize_at is None
    if walking and (args.until is None or None in (args.config, args.policy, args.identity)):
        raise SystemExit("a run needs --until, --config, --policy and --identity")
    if args.room is not None and len(args.unit) != 1:
        raise SystemExit("--room names one unit's room: give one --unit with it")
    args.unit = list(dict.fromkeys(args.unit))
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
