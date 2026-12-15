"""Execute a unit-window stimulus through the live writers and real wake poller."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from evals.case import Case, Stimulus
from evals.frontdoor import Settled
from evals.journey_graph import Cause, JourneyGraph
from nora.subject.eval_evidence import EvidenceError, current
from nora.subject.journey import JourneyDriver
from nora.subject.obtain import SemanticClock
from nora.subject.window_hide import hide_clone_recorded_reminder_deliveries
from nora.subject.window_mark import mark_window
from nora.subject.window_run import owning_wake_passes, run_window


def case_window_spans(case: Case, cut: datetime) -> tuple[tuple[datetime, datetime | None], ...]:
    """Return `(since, until)` spans for each window stimulus declared in `case`."""
    spans: list[tuple[datetime, datetime | None]] = []
    for index, stimulus in enumerate(case.stimuli):
        window = stimulus.window
        if window is None:
            continue
        since = (
            datetime.fromtimestamp(window.since_ms / 1000, UTC)
            if window.since_ms is not None
            else cut
        )
        if window.until_ms is not None:
            until: datetime | None = datetime.fromtimestamp(window.until_ms / 1000, UTC)
        elif window.duration is not None and (window.since_ms is not None or index == 0):
            until = since + window.duration
        else:
            until = None
        spans.append((since, until))
    return tuple(spans)


async def hide_window_deliveries(database_url: str, case: Case, cut: datetime) -> int:
    """Hide recorded reminder deliveries for `case`'s windows and record the count."""
    spans = case_window_spans(case, cut)
    if not spans:
        return 0
    hidden = await hide_clone_recorded_reminder_deliveries(database_url, windows=spans)
    if (evidence := current()) is not None:
        evidence.record(
            "window.hidden_recorded_deliveries",
            count=hidden.count,
            reminders=hidden.reminder_count,
            windows=[
                {
                    "since_ms": int(since.timestamp() * 1000),
                    "until_ms": int(until.timestamp() * 1000) if until is not None else None,
                }
                for since, until in spans
            ],
        )
    return hidden.count


def _window_bounds(
    case: Case, stimulus: Stimulus, index: int, clock: SemanticClock,
) -> tuple[datetime, datetime]:
    window = stimulus.window
    assert window is not None
    now = clock()
    if window.since_ms is not None:
        since = datetime.fromtimestamp(window.since_ms / 1000, UTC)
    elif index == 0:
        since = datetime.fromtimestamp(case.anchor.before_ms / 1000, UTC)
    else:
        since = now
    if window.until_ms is not None:
        until = datetime.fromtimestamp(window.until_ms / 1000, UTC)
    elif window.duration is not None:
        until = since + window.duration
    else:
        raise EvidenceError("window requires until_ms or duration")
    if until <= since:
        raise EvidenceError("window requires since < until")
    if until <= now:
        raise EvidenceError("window end precedes semantic clock")
    return since, until


async def run_window_stimulus(
    case: Case, driver: JourneyDriver, stimulus: Stimulus, index: int,
    graph: JourneyGraph, clock: SemanticClock, *,
    advance: Callable[[datetime, str], None], timeout_seconds: float,
) -> Settled:
    """Mark `(since, until]` via live writers, run wakes to completion, and return its receipt."""
    evidence = current()
    assert evidence is not None
    window = stimulus.window
    assert window is not None
    since, until = _window_bounds(case, stimulus, index, clock)
    declared: dict[str, Any] = {
        "since_ms": int(since.timestamp() * 1000),
        "until_ms": int(until.timestamp() * 1000),
    }
    if window.item is not None:
        declared["item"] = window.item
    evidence.record(
        "stimulus.started", stimulus_id=stimulus.id, input=declared,
        at_ms=driver.semantic_now_ms(),
    )
    with clock.held():
        marked = await mark_window(driver.engine, driver.subject, since=since, until=until)
    not_replayed = list(marked.not_replayed)
    evidence.record(
        "window.marked", stimulus_id=stimulus.id,
        since_ms=declared["since_ms"], until_ms=declared["until_ms"],
        counts=dict(marked.counts), not_replayed=not_replayed,
    )
    run = await run_window(
        driver, clock, since=since, until=until, advance=advance,
        timeout_seconds=timeout_seconds,
    )
    closed_passes = tuple(wake.pass_id for wake in run.wakes if wake.state == "closed")
    receipt: dict[str, Any] = {
        "since_ms": declared["since_ms"],
        "until_ms": declared["until_ms"],
        "marked": dict(marked.counts),
        "not_replayed": not_replayed,
        "wakes": [
            {
                "pass_id": wake.pass_id,
                "at_ms": int(wake.claimed_at.timestamp() * 1000),
                "item_count": wake.item_count,
                "state": wake.state,
            }
            for wake in run.wakes
        ],
        "unclaimed_context": run.unclaimed_context,
        "window_passes": list(closed_passes),
    }
    if window.item is not None:
        async with driver.engine.connect() as conn:
            graph_id = await graph.message_id(
                conn, Cause(source_id=window.item, since=since, until=until),
            )
        if graph_id is None:
            raise EvidenceError("window item is outside window or unit scope")
        item_passes = await owning_wake_passes(
            driver.engine, driver.subject.unit, graph_id, closed_passes,
        )
        receipt["item_source_id"] = window.item
        receipt["item_passes"] = list(item_passes)
    return Settled("settled", receipt)
