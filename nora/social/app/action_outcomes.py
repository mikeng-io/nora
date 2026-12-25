"""What a social act's end is called, and what may be kept of it."""

from __future__ import annotations

from collections.abc import Mapping

from nora.domain.instagram_links import shortcode_of
from nora.domain.observations import object_handle
from nora.domain.social_actions import (
    ActionAuthority,
    ActionFailureKind,
    ActionOutcome,
    SocialActionAdapter,
    WriteCap,
    closed_code,
)
from nora.memory import Outcome
from nora.social.app.action_policy import ActionStatus

#: Every adapter failure as (status, reason). The adapter's own text is never repeated.
FAILURES: Mapping[ActionFailureKind, tuple[ActionStatus, str]] = {
    ActionFailureKind.HALT: ("unavailable", "account_halted"),
    ActionFailureKind.RATE_LIMITED: ("unavailable", "rate_limited"),
    ActionFailureKind.NOT_FOUND: ("nothing_found", "not_found"),
    ActionFailureKind.UNSUPPORTED: ("unavailable", "unsupported"),
    ActionFailureKind.REFUSED: ("refused", "bridge_refused"),
    ActionFailureKind.UNAVAILABLE: ("unavailable", "unavailable"),
}


def destination(network: str, account: str, verb: WriteCap, target: str = "") -> str:
    """An act's destination; without a target, how every destination of this verb begins."""
    return f"{network}:{account}:{verb.value}:{target}"


def shown_facts(authority: ActionAuthority) -> dict[str, object]:
    """What an outcome may say. Her graph shows it to models, so no account id enters."""
    kind, _, value = authority.canonical_target_id.partition(":")
    if kind == "post":
        target = f"post:{value}"
    elif kind == "story":  # Its author's account id follows the media id.
        target = f"story:{shortcode_of(value.partition('_')[0])}"
    else:
        target = authority.target_label or object_handle(
            "profile", authority.canonical_target_id,
            account_key=f"{authority.network}:{authority.account}")
    return {"network": authority.network, "verb": authority.verb.value, "target": target}


def to_act_outcome(authority: ActionAuthority, outcome: ActionOutcome, words: str) -> Outcome:
    said = {"words": words} if words else {}
    if outcome.ok:
        return Outcome("done", {**shown_facts(authority), **said})
    if outcome.failure is ActionFailureKind.TIMEOUT:
        return Outcome("uncertain", {"detail": closed_code(outcome.detail, "uncertain"), **said})
    return Outcome(
        "failed",
        {
            "failure": outcome.failure.value if outcome.failure else "unavailable",
            "detail": closed_code(outcome.detail),
        },
    )


async def reconcile_read_back(
    adapter: SocialActionAdapter, authority: ActionAuthority, act_id: str,
) -> Outcome:
    """Absence proves nothing while the act may still run, so only the bridge may say it failed."""
    progress = await adapter.act_progress(act_id=act_id)
    if progress == "not_done":
        return Outcome("failed", {"reconciled": True, "absent": True})
    if progress == "done" or (progress == "uncertain" and await adapter.verify_state(
        verb=authority.verb, canonical_target_id=authority.canonical_target_id,
    )):
        return Outcome("done", {**shown_facts(authority), "reconciled": True})
    return Outcome("uncertain", {"reconciled": False})


__all__ = ["FAILURES", "destination", "reconcile_read_back", "shown_facts", "to_act_outcome"]
