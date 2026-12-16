"""Validate Cognition reminder requests against live scheduling limits, room policy, cited
evidence and pending acts before writing. Disclosure is re-run when the reminder fires.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

REMIND_VERBS: tuple[str, ...] = ("remind", "remind_move", "remind_cancel")
INTENTS: tuple[str, ...] = ("tell", "ask")


@dataclass(frozen=True, slots=True)
class PendingRemind:
    """One of Nora's own pending reminders, as the dedupe rule reads it."""

    reminder_ref: str
    platform: str
    conversation_id: str
    subject_rows: tuple[str, ...]
    #: The resolved shared-object `(kind, id)` the row was written against, and
    #: the action it named. `None`/"" for rows written before subject stamping:
    #: an unsubjected row can never conflict-match a resolved one.
    subject: tuple[str, str] | None = None
    action: str = ""
    #: The row's `intent` (`tell`/`ask`) — same subject+intent under a
    #: different action key is a renamed duplicate until the producer says
    #: the second act is a new one on purpose.
    intent: str = ""


@dataclass(frozen=True, slots=True)
class RemindRefusal:
    reason: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class RemindContext:
    """Live scheduling limits and room facts supplied by the caller so Cognition and interactive
    reminders apply the same rules.
    """

    #: The room's `proactive` flag (`Policy.proactive_allowed`): may Nora reach
    #: this room unasked at all.
    room_proactive: bool = True
    #: A cited row is a value that is only abduced: the act must be an `ask`.
    abduced_subject: bool = False
    #: The live ceiling (`ReminderCaps.max_pending_per_requester`, `None`: none)
    #: and how many pending rows Nora's own requester id already holds
    #: (`ReminderStore.count_pending`, a series counted as one).
    max_pending: int | None = None
    live_pending: int = 0
    #: The live lead and horizon, and the clock and the moment asked for, all in
    #: epoch milliseconds / seconds / days; any left `None` leaves the three time
    #: checks out.
    now_ms: int | None = None
    at_ms: int | None = None
    min_lead_seconds: int | None = None
    max_horizon_days: int | None = None


def check_remind_time(ctx: RemindContext) -> RemindRefusal | None:
    """The moment: ahead, no nearer than the lead, no further than the
    horizon. The live tool's own order and wording, without its numbers."""
    if ctx.now_ms is None or ctx.at_ms is None:
        return None
    if ctx.at_ms <= ctx.now_ms:
        return RemindRefusal(
            "past",
            "That moment has already gone. Work out the date again and give one "
            "exact moment ahead.",
        )
    if ctx.min_lead_seconds is not None and ctx.at_ms - ctx.now_ms < ctx.min_lead_seconds * 1000:
        return RemindRefusal(
            "too_soon", "That is near enough that it would be said now. Set it further out.",
        )
    if (
        ctx.max_horizon_days is not None
        and ctx.at_ms - ctx.now_ms > ctx.max_horizon_days * 86_400_000
    ):
        return RemindRefusal(
            "too_far", "That is further out than anything is held. Set it nearer the time.",
        )
    return None


def check_remind(
    *, subject_rows: Sequence[str], intent: str, platform: str, conversation_id: str,
    pending: Sequence[PendingRemind], context: RemindContext | None = None,
    subject: tuple[str, str] | None = None,
    action: str = "",
    extra_destinations: Sequence[tuple[str, str]] = (),
) -> RemindRefusal | None:
    """Deduplicate by subject and action across rooms unless multiple destinations are explicit.
    Unresolved subjects use citations within a room. Omit numeric caps because they discourage
    the model from acting.
    """
    if not subject_rows:
        return RemindRefusal("no_citations", "a reminder must cite at least one row")
    if intent not in INTENTS:
        return RemindRefusal("bad_intent", f"intent must be one of {INTENTS}")
    ctx = context or RemindContext()
    if not ctx.room_proactive:
        return RemindRefusal(
            "room_not_proactive", "you may not reach that room unasked",
        )
    if ctx.abduced_subject and intent != "ask":
        return RemindRefusal(
            "abduced_must_ask",
            "a row you cite is only your best explanation, not something anyone said: "
            "ask the room about it, do not tell it",
        )
    timing = check_remind_time(ctx)
    if timing is not None:
        return timing
    covered = {(platform, conversation_id), *extra_destinations}
    if subject is not None:
        conflicts = [
            p for p in pending
            if p.subject == subject and p.action == (action or intent)
        ]
        pending_dests = {(p.platform, p.conversation_id) for p in conflicts}
        uncovered = pending_dests - covered
        if uncovered:
            return RemindRefusal(
                "conflict_other_room",
                "the same act is already pending for "
                + ", ".join(sorted(f"{p}:{c}" for p, c in uncovered))
                + "; name that room too if you mean both, or move or cancel that one",
            )
        if pending_dests and covered <= pending_dests:
            return RemindRefusal(
                "duplicate_pending",
                "the same act is already pending for every room you named",
            )
    else:
        duplicate = any(
            p.platform == platform and p.conversation_id == conversation_id
            and set(p.subject_rows) == set(subject_rows)
            for p in pending
        )
        if duplicate:
            return RemindRefusal(
                "duplicate_pending", "an identical reminder is already pending for this room",
            )
    if ctx.max_pending is not None and ctx.live_pending >= ctx.max_pending:
        return RemindRefusal(
            "pending_ceiling",
            "You already have enough of your own waiting. Let some fire before "
            "deciding more.",
        )
    return None
