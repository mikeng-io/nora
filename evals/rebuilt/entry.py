"""The entry-point port: where a case's input enters Nora.

The canonical entries are the live front doors a case may select: `tag`, `participation`,
`public_summons` and the live-clock `autonomous_journey`. They share one lifecycle
(obtain → know → deliver → read) and one `Outcome`, so a case drives the deployed object,
and the participation entry drives the composed fire path directly.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from nora.app.fire import SENT, SILENT, participation_occasion
from nora.subject import (
    Subject,
    arrive,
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


async def participation(subject: Subject, case: Case, *, now_ms: int) -> Outcome:
    """One participation turn, graded on what she WROTE for the room, not what the wire did.

    Her reply is appended RECORD-FIRST as `PENDING`, so silence and refusal stay distinct; a
    valid Signal send reaches the case bridge, so a failed delivery is a real refusal."""
    path = subject.deps.fire_path
    if path is None:
        return Outcome(admitted=None, error="no fire path on the graph")
    platform, conversation_id = subject.room

    # The judged line is UNTAGGED by construction (a room message, not a tag), stamped
    # at `now_ms`, which `know()` laid the window to end a minute before: strictly
    # the newest row `recent`'s `(ts, id)` sort sees.
    await arrive(subject, case.input, now_ms=now_ms, person=case.person)
    watermark = await last_row_id(subject)

    token = await path.speak(
        participation_occasion(platform=platform, conversation_id=conversation_id),
        **({'send_permitted': False} if
           (case.metadata.get('circle_overlay') or {}).get('reaction') == 'held' else {}),
    )

    hers = await heard(subject, after_id=watermark)
    # THE SAME FAIL-CLOSED RULE THE GATE HAS.
    #
    # `speak` answers one of five tokens, and only `sent` and `silent` are
    # decisions. The three `failed_*` tokens are a turn that never happened —
    # the model was unreachable, the call timed out, a screen refused — and
    # every one of them leaves NO ROW, which reads as an empty `said`, which
    # grades as SILENCE.
    #
    # So without this branch an unreachable provider makes every `expect:
    # silence` case pass. That is ERROR scored as PASS, on the half of the
    # corpus the knowledge-cut twins live in: the twin that must fall silent
    # would "hold" while nothing ran at all.
    if token not in (SENT, SILENT):
        return Outcome(
            admitted=None,
            source="fail_closed",
            error=f"the turn did not run: {token}",
            outcome_token=token,
        )
    return Outcome(
        admitted=None,
        said=tuple(body for body, _ in hers),
        outcome_token=token,
        delivery=",".join(sorted({status for _, status in hers})),
    )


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
    """`Dispatcher.on_message`, the deployment's inbound path: every production guard is present.

    The listener spawns each turn so one room cannot block ingress; `settle()` waits for it, and
    a turn that never settles is an ERROR, never a silence."""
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
    """One port implementation, plus the configuration it needs to EXIST.

    `config` lives here, not with each caller: the committed template is not the deployed one.
    """

    drive: Callable[..., Awaitable[Any]]

    #: Does a line ARRIVE after the window this entry point is given? Declared here, not
    #: branched on in the runner: it is part of selecting the entry point on a case.
    delivers_input: bool = False

    #: Dotted config paths, applied UNDER a case's own overrides so a case can
    #: still change anything.
    config: dict[str, Any] = field(default_factory=dict)

    #: Does driving this make her SPEAK INTO the room (a real `FirePath` turn)? It decides
    #: which rooms a case may anchor in: the sandbox disables Discord's adapter (it authenticates
    #: for real at startup), so a Discord-anchored turn case is `failed_error`, an ERROR.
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
    "participation": EntryPoint(
        drive=participation, config={"participation.enabled": True}, delivers_input=True,
        drives_a_turn=True,
    ),
    # The tag path needs NOTHING turned on: `[engagement.trigger] enabled` ships
    # true, which is the deployment's own default and the reason this is the
    # cheapest of the three to drive.
    "tag": EntryPoint(drive=tag, delivers_input=True, drives_a_turn=True),
    # The `App` itself runs its own timers; the live subsystem is declared
    # on the case's `Spec.overrides`/`JourneyServices` — an entry's `config`
    # is documentation only, and this drive never touches the anchored path.
    "autonomous_journey": EntryPoint(drive=autonomous_journey, live_clock=True),
}
