"""Replay one unit's observed graph history through the shared wake pass."""

import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from itertools import batched
from typing import Protocol

from nora.domain.graph_stimuli import ITEM_STIMULUS, GraphStimulus
from nora.memory import ReplayCoverage, ReplayItem, WakeClaim, WakeGroup, WakeOutcome


class ReplayStore(Protocol):
    def unit_lock(self, unit: str) -> AbstractAsyncContextManager[None]: ...

    async def coverage(
        self, unit: str, until: datetime, *, since: datetime | None = None,
        room: str | None = None,
    ) -> ReplayCoverage: ...

    async def record(
        self, unit: str, pass_id: str, clock: datetime, inputs: dict[str, str],
    ) -> None: ...


class ReplayWake(Protocol):
    async def run(self, claimed: WakeClaim) -> WakeOutcome: ...


@dataclass(frozen=True, slots=True)
class ReplayReport:
    coverage: ReplayCoverage
    batches: tuple[WakeClaim, ...]
    closed: int = 0
    failed: str | None = None


def _batches(
    unit: str, pending: Sequence[tuple[ReplayItem, str | None]], batch_max: int,
) -> Iterator[WakeClaim]:
    groups: dict[str | None, list[GraphStimulus]] = defaultdict(list)
    for item, direct in pending:
        groups[direct].append(item.stimulus or GraphStimulus(
            unit, ITEM_STIMULUS.get(item.source, "new_item"), item.graph_id, item.clock,
            item.source, room=item.origin,
        ))
    batches = [
        WakeClaim(WakeGroup(unit, direct), items, items[-1].eligible_at, "batch")
        for direct, stimuli in groups.items()
        for items in batched(sorted(stimuli, key=lambda s: (
            s.eligible_at, s.kind, s.graph_id, s.occurrence,
        )), batch_max)
    ]
    yield from sorted(batches, key=lambda batch: (batch.claimed, batch.stimuli[0].graph_id))


class GraphReplay:
    """Replays pending inputs up to `until`; `since` and `room` bound which ones batch.

    A bound narrows the batches and what counts as left over, never what a wake reads."""

    def __init__(
        self, store: ReplayStore, batch_max: int, *,
        since: datetime | None = None, room: str | None = None,
    ) -> None:
        self._store = store
        self._batch_max = batch_max
        self._since = since
        self._room = room

    async def _coverage(self, unit: str, until: datetime) -> ReplayCoverage:
        return await self._store.coverage(unit, until, since=self._since, room=self._room)

    async def inspect(self, unit: str, until: datetime) -> ReplayReport:
        coverage = await self._coverage(unit, until)
        return ReplayReport(coverage, tuple(_batches(unit, coverage.pending, self._batch_max)))

    async def run(self, unit: str, until: datetime, wake: ReplayWake) -> ReplayReport:
        async with self._store.unit_lock(unit):
            plan = await self.inspect(unit, until)
            if plan.coverage.unavailable_inputs:
                # An input with no proven role inside the bounds stops the run before any wake.
                return ReplayReport(plan.coverage, plan.batches, 0, "unavailable_inputs")
            closed = 0
            failure: str | None = None
            for batch in plan.batches:
                outcome = await wake.run(batch)
                if outcome.state == "failed":
                    failure = outcome.cause
                    break
                inputs = dict(outcome.observed)
                if tuple(inputs) != tuple(stimulus.graph_id for stimulus in batch.stimuli):
                    failure = "input_mismatch"
                    break
                await self._store.record(unit, batch.pass_id, batch.claimed, inputs)
                closed += 1
            coverage = await self._coverage(unit, until) if closed else plan.coverage
            return ReplayReport(coverage, plan.batches, closed, failure)


def _instant(value: str) -> datetime:
    try:
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is None:
            raise ValueError
    except ValueError:
        raise argparse.ArgumentTypeError("use an ISO 8601 timestamp with an offset") from None
    return instant


async def _entry(argv: Sequence[str] | None = None) -> int:
    from nora.app.cli import CliError, _config
    from nora.app.composition_wake_history import replay_dependencies
    from nora.app.startup import StartupError
    from nora.memory import RetrievalUnavailableError

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.toml")
    parser.add_argument("--unit", required=True)
    parser.add_argument("--until", required=True, type=_instant)
    parser.add_argument("--since", type=_instant)
    parser.add_argument("--room", help="a room key, platform:conversation_id")
    parser.add_argument("--inspect", action="store_true")
    args = parser.parse_args(argv)
    try:
        async with replay_dependencies(_config(args), inspect=args.inspect) as (store, wake, count):
            replay = GraphReplay(store, count, since=args.since, room=args.room)
            report = (await replay.inspect(args.unit, args.until) if wake is None
                      else await replay.run(args.unit, args.until, wake))
    except (CliError, StartupError, RetrievalUnavailableError) as exc:
        print(f"Replay unavailable: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({
        "batches": [{"clock": batch.claimed.isoformat(), "items": len(batch.stimuli)}
                    for batch in report.batches],
        "closed": report.closed,
        "pending": len(report.coverage.pending),
        "not_observable": dict(Counter(report.coverage.not_observable.values())),
        "unavailable_inputs": report.coverage.unavailable_inputs,
        "unavailable_outside": report.coverage.unavailable_outside,
        "failed": report.failed,
    }))
    return int(
        report.failed is not None
        or bool(report.coverage.unavailable_inputs)
        or (not args.inspect and bool(report.coverage.pending))
    )


if __name__ == "__main__":
    sys.exit(asyncio.run(_entry()))
