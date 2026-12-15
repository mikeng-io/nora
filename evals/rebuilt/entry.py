"""The entry-point port: where a case's input enters Nora.

The canonical entries are the live front doors a case may select: `tag`,
`public_summons` and the live-clock `autonomous_journey`.
They share one lifecycle (obtain → know → deliver → read) and one `Outcome`,
so a case drives the deployed object rather than a second assembly of it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from nora.subject import (
    Subject,
    deliver,
    heard,
    last_row_id,
    settle,
    silent_failures,
    watch,
)

from .autonomous_journey import autonomous_journey
from .domain import Case, Outcome


async def public_summons(subject: Subject, case: Case, *, now_ms: int) -> Outcome:
    from datetime import UTC, datetime

    from nora.domain.summons import SummonsContext, ThreadRow, render_summons
    from nora.subject.public_summons import turn

    now = datetime.fromtimestamp(now_ms / 1000, UTC)
    context = SummonsContext('generated-circle-public', now, case.input, 'generated_speaker',
        now, 'generated_author', 'Generated public food discussion.', None, (), 0,
        (ThreadRow('generated_speaker', case.input, now, True),), 0)
    prior_failures = silent_failures(subject)
    said, failure = await turn(subject, context)
    failed = failure in ('failed', 'timed_out') or silently_failed(
        silent_failures(subject) - prior_failures, said=said,
    )
    return Outcome(admitted=None, said=said, shown=render_summons(context),
        error=f'public turn failed: {failure or "invocation failure"}' if failed else None,
        outcome_token='public_staged' if said else 'public_silent', delivery='staged')


def silently_failed(counted: float, *, said: tuple[str, ...]) -> bool:
    """Did the turn fail silently — as opposed to replying, or declining?

    `nora_silent_failures_total` answers *"she did not speak and it was not a
    choice"*, so it only says that when she did not speak. A turn that DID
    reply and then had a SECOND delivery refused by a guard moves the counter
    too, and reading that as a failed turn makes a real reply an ERROR — the
    opposite mistake to the one the counter is here for, and just as wrong.

    A function rather than an inline `and` so the rule can be pinned without a
    subject: both directions matter and only one of them is obvious.
    """
    return bool(counted) and not said


async def tag(subject: Subject, case: Case, *, now_ms: int) -> Outcome:
    """Deliver through the deployed dispatcher and wait for the spawned turn."""
    # The case's input VERBATIM. Nothing is prepended and no trigger is
    # inserted: whether the message engages her is exactly the deployment's
    # decision, made by `nora/tag.py` inside ingest, and it is the whole subject
    # of two of the corpora that land here. `no_trigger.yaml`'s twelve cases are
    # near-misses of a specific string — a helpfully-added trigger would turn
    # every one of them into a hit and the suite would report a perfect score
    # for a rule it had stopped testing.
    body = case.input
    # BEFORE delivering, and nothing is written here: ingest's audit stage
    # appends the inbound row itself, so pre-writing it would put the message in
    # the transcript twice.
    watermark = await last_row_id(subject)
    failures_before = silent_failures(subject)
    # BEFORE the line arrives: what this case fired is every task spawned from
    # here on, never what the graph already carried (the compute poller, a
    # pre-flight still reading).
    spawned = watch(subject)
    await deliver(subject, body, now_ms=now_ms, person=case.person, mention=case.mention)
    if not await settle(subject, spawned=spawned):
        return Outcome(
            admitted=None,
            source="fail_closed",
            error="the turn never settled within the timeout",
        )

    # THE FAIL-CLOSED RULE, and this path has no other signal for it.
    #
    # `Dispatcher.on_message` returns `None` and hands the turn to a background
    # task, so unlike the gate (`source`) and the turn (`speak`'s token) there
    # is nothing here to read. With no provider reachable it would return
    # `error=None, admitted=False, said=()` — a verdict from a run that reached
    # no model. Every corpus that lands here expects a REPLY, so that would
    # fail (or, with an expectation flipped, pass) every case for a reason no
    # number shows.
    #
    # `nora_silent_failures_total` is production's own counter for "she did not
    # speak and it was not a choice". Reading the deployment's instrumentation
    # rather than inventing a signal is the point: the thing that tells an
    # operator the turn broke is the thing that tells the suite.
    failed = silent_failures(subject) - failures_before
    hers = await heard(subject, after_id=watermark)
    if silently_failed(failed, said=tuple(b for b, _ in hers)):
        return Outcome(
            admitted=None,
            source="fail_closed",
            error=f"the turn failed silently ({failed:g} counted)",
        )
    return Outcome(
        admitted=bool(hers),
        said=tuple(b for b, _ in hers),
        delivery=",".join(sorted({st for _, st in hers})),
    )


@dataclass(frozen=True, slots=True)
class EntryPoint:
    """How a case enters the subject and what that entry needs."""

    drive: Callable[..., Awaitable[Any]]

    #: Does a line ARRIVE after the window this entry point is given?
    #:
    #: Declared here rather than branched on in the runner: the entry point is
    #: a selection on a case, and whether its input arrives after the seeded
    #: window is part of that selection.
    delivers_input: bool = False

    #: Room turns require a platform adapter for the destination.
    drives_a_turn: bool = False

    public_audience: bool = False

    #: The `App`'s own live-clock scheduling loop drives this entry — real
    #: ingress, admission, the deployment's timers, cognition, fire — never
    #: a `snapshot:` instant and never a forced wake.
    live_clock: bool = False


#: The port's implementations, by the name a case selects. A new suite over an
#: existing entry point adds NOTHING here; a test pins that.
ENTRY_POINTS = {
    "public_summons": EntryPoint(drive=public_summons, public_audience=True),
    "tag": EntryPoint(drive=tag, delivers_input=True, drives_a_turn=True),
    # Live-clock cases declare their own services and overrides.
    "autonomous_journey": EntryPoint(drive=autonomous_journey, live_clock=True),
}
