from __future__ import annotations

import logging

from nora.agent.reply_access import ACCESS_UNAVAILABLE, NOT_ALLOWED, NOT_OPEN
from nora.agent.toolkit.results import (
    ACCESS_NOT_TOLD,
    NO_LONGER_ALLOWED,
    NOBODY_WAITS,
    NOT_FOR_ALL_HERE,
    SPOKEN_SINCE,
    _record,
)
from nora.domain.engagement import WENT_ON
from nora.domain.observation_render import parse_handle
from nora.domain.observations import SourceScope
from nora.domain.polls import LIMITS, poll_problem, votes_supported
from nora.domain.self_presence import platform_name
from nora.memory import ACTED_INSTEAD, STOPPED

log = logging.getLogger("nora.tools")

#: How a deliverer outcome reads to the model. Anything else is a guard's refusal.
_OUTCOMES = {
    "sent": ("ok", None),
    "held": ("held_for_review", "The {act} is on hold for review. Do not repeat it."),
    STOPPED: ("held_for_review",
              "A person stopped the matter this {act} is for, so nothing was posted. "
              "Do not repeat it."),
    "send_uncertain": (
        "unavailable",
        "The {act} may or may not have reached the room. Do not retry it or say it did."),
    "send_failed": ("unavailable", "The {act} was not posted. Say so plainly."),
    "audit_write_failed": ("unavailable", "The {act} was not posted. Say so plainly."),
    "hold_unconfirmed": ("unavailable", "The {act} was not posted. Say so plainly."),
    ACCESS_UNAVAILABLE: ("unavailable", ACCESS_NOT_TOLD),
    NOT_ALLOWED: ("refused", NO_LONGER_ALLOWED),
    NOT_OPEN: ("refused", NOT_FOR_ALL_HERE),
    WENT_ON: ("refused", SPOKEN_SINCE),
    ACTED_INSTEAD: ("refused", NOBODY_WAITS),
    "poll_spent": ("refused", "You already posted or tried a poll this turn. Post no other."),
    "unsupported": ("unavailable", "{platform} cannot carry this. Answer in words."),
}
_REFUSED = "A guard blocked the {act}. Do not repeat the same words."


def _result(outcome: str, *, act: str, platform: str, done: str) -> dict:
    status, note = _OUTCOMES.get(outcome, ("refused", _REFUSED))
    return {"status": status,
            "note": (note or done).format(act=act, platform=platform_name(platform))}


def _make_poll_create(deps):
    deliverer = deps.deliverer
    metrics = deps.metrics

    async def poll_create(question: str, options: list[str], multiple: bool = False) -> dict:
        """Post a poll in this room when somebody asks you to run one.

        A poll that arrives is your answer here, so you end the turn with it.
        Statuses: ok, held_for_review, refused, unavailable.

        Args:
            question: The question people answer.
            options: The choices, in the order shown.
            multiple: True to let each person pick more than one."""
        platform = deps.room.platform
        if deliverer is None or deps.conversation_type == "public":
            _record(metrics, "poll_create", "unavailable", reason="unwired")
            return {"status": "unavailable", "note": "This turn cannot post a poll here."}
        if platform not in LIMITS:
            _record(metrics, "poll_create", "unavailable", reason="unsupported")
            return {"status": "unavailable",
                    "note": f"{platform_name(platform)} cannot carry a poll. Answer in words."}
        if deps.conversation_type == "dm" and not LIMITS[platform].dms:
            _record(metrics, "poll_create", "unavailable", reason="unsupported")
            return {"status": "unavailable", "note": f"I can post a {platform_name(platform)} "
                    "poll only in a group. Answer in words."}
        labels = tuple(str(o).strip() for o in options)
        problem = poll_problem(platform, question.strip(), labels)
        if problem is not None:
            _record(metrics, "poll_create", "refused", reason="limits")
            return {"status": "refused", "note": f"{problem} Nothing was posted."}
        outcome = await deliverer.poll(
            question=question.strip(), options=labels, multiple=bool(multiple))
        hours = LIMITS[platform].open_hours
        closes = f" It closes in {hours} hours." if hours else ""
        result = _result(outcome, act="poll", platform=platform,
                         done=f"The poll is posted and it is your answer.{closes} End your turn.")
        _record(metrics, "poll_create", result["status"], options=len(labels))
        return result

    return poll_create


def _make_poll_vote(deps):
    deliverer = deps.deliverer
    metrics = deps.metrics
    observations = deps.observations

    async def poll_vote(object: str, options: list[str]) -> dict:
        """Vote in a recorded poll when somebody asks you to vote.

        Vote only when asked, never on your own initiative. Your vote replaces your
        earlier one in that poll.
        Statuses: ok, held_for_review, refused, nothing_found, unavailable.

        Args:
            object: A poll handle returned by poll_list or poll_read.
            options: The labels of the options to choose."""
        platform = deps.room.platform
        scope = SourceScope(platform=platform, account_key="",
                            conversation_id=deps.bound_conversation_id)
        if deliverer is None or observations is None:
            _record(metrics, "poll_vote", "unavailable", reason="unwired")
            return {"status": "unavailable", "note": "This turn cannot vote here."}
        if not votes_supported(platform):
            _record(metrics, "poll_vote", "unavailable", reason="unsupported")
            return {"status": "unavailable",
                    "note": f"{platform_name(platform)} does not let you vote. Say so."}
        if parse_handle(object)[0] != "poll":
            _record(metrics, "poll_vote", "unavailable", reason="handle_kind")
            return {"status": "unavailable",
                    "note": "Use a poll handle from poll_list or poll_read."}
        try:
            head = await observations.head_for_handle(scope=scope, handle=object)
        except Exception:
            log.exception("poll_vote read failed")
            _record(metrics, "poll_vote", "unavailable", reason="read")
            return {"status": "unavailable", "note": "I can't read that poll right now. Say so."}
        if head is None:
            _record(metrics, "poll_vote", "nothing_found")
            return {"status": "nothing_found", "note": "No recorded poll has that handle here."}
        refs, problem = _choice(head.state, options)
        if problem is not None:
            _record(metrics, "poll_vote", "refused", reason="choice")
            return {"status": "refused", "note": f"{problem} Nothing was sent."}
        outcome = await deliverer.vote(poll=head.object_ref, options=refs)
        result = _result(outcome, act="vote", platform=platform,
                         done="Your vote is in. It replaces any earlier vote of yours.")
        _record(metrics, "poll_vote", result["status"], options=len(refs))
        return result

    return poll_vote


def _label(value: object) -> str:
    return " ".join(str(value or "").split()).casefold()


def _choice(state: dict, labels: list[str]) -> tuple[tuple[str, ...], str | None]:
    """The option refs a set of labels names, or what to change before voting."""
    if state.get("state") in ("closed", "withdrawn"):
        return (), "That poll is closed."
    by_label: dict[str, list[str]] = {}
    for ref, entry in (state.get("options") or {}).items():
        if label := _label((entry or {}).get("label")):
            by_label.setdefault(label, []).append(ref)
    if not by_label:
        return (), "That poll's options are not recorded, so I cannot vote in it."
    wanted = list(dict.fromkeys(_label(label) for label in labels))
    if not wanted:
        return (), "Choose at least one option."
    if state.get("multi_select") is not True and len(wanted) > 1:
        return (), "That poll takes one choice."
    if missing := [w for w in wanted if w not in by_label]:
        # Members write the labels, so they stay out of the note and in poll_read's framed answer.
        return (), f"No option is called {missing[0]!r}. Use poll_read to see the options."
    if doubled := [w for w in wanted if len(by_label[w]) > 1]:
        return (), f"Two options are called {doubled[0]!r}, so I cannot tell which one you mean."
    return tuple(by_label[w][0] for w in wanted), None
