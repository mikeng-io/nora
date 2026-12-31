"""A turn that left nothing but its progress mark runs again: after a stop, after a failure of its
own or the loss of its room while attempts remain, and when its reply waits for access, as its
message does at ingest, put back without spending an attempt. Access is asked about before another
model call is paid for. The turn's row says so until just before the first thing that may last, and
again where that was a send that never left; otherwise it never runs again."""

from __future__ import annotations

import logging
from typing import Any

from nora.agent.reply_access import ACCESS_UNAVAILABLE as ACCESS_UNAVAILABLE
from nora.agent.reply_access import TIMED_OUT as TIMED_OUT
from nora.agent.reply_access import UNANSWERED as UNANSWERED
from nora.agent.reply_access import ReplyAccess
from nora.app.bridge_payloads import _decision_from_dict
from nora.domain.actions import ActionOwner
from nora.domain.lineage import PORTAL
from nora.domain.ports import EngagementRequest
from nora.engagement.stages.indicate import ACK, GAVE_UP
from nora.people import marked_in_the_portal
from nora.platform.bridge.rehydrate import message_from_dict

log = logging.getLogger("nora.app.turn_access")

#: Seconds a turn that failed by itself waits before each further try; after them it has ended.
_PAUSES = (5.0, 15.0, 30.0, 60.0, 120.0)
#: What an action in the ledger may be in when it had an effect.
_BEGUN = ("started", "confirmed", "uncertain")


def owed_again(work: Any) -> bool:
    """Whether the turn's row says that it left nothing but a progress mark."""
    return bool((work.result or {}).get("owed_again"))


def has_acted(work: Any, ledger: list[dict[str, Any]]) -> bool:
    """Whether an earlier run may have done what a second one would do twice. The turn's own word
    decides, and an act in the ledger that is more than a progress mark is believed before it."""
    if (work.result or {}).get("owed_again") is False:
        return True
    begun = [action for action in ledger if action["state"] in _BEGUN]
    return bool(begun) and not (
        owed_again(work) and all(action["op"] == "react" for action in begun))


def after_failure(work: Any) -> tuple[str, float | None]:
    """The state a failure leaves the turn in, and in how many seconds it is due again."""
    if work.attempts >= len(_PAUSES):
        return "failed_retained", None
    return "retryable_failure", _PAUSES[work.attempts]


async def note(runner: Any, work: Any, owed: bool) -> bool:
    """Say whether the turn may run again: not, before it does something that may last. False:
    another has the turn."""
    owned: bool = await runner._store.set_owed_again(
        work.id, generation=work.generation, owed=owed)
    return owned


async def room_lost(runner: Any, work: Any) -> None:
    """Put back a turn that lost its room, to wait as after a failure. Past the last try its row
    says that it may not run again, so that its next claim ends it and closes its mark."""
    _, pause = after_failure(work)
    if pause is None:
        await note(runner, work, False)
    await runner._repark(work, seconds=pause or 0, reason="lease_lost")


async def put_back(runner: Any, work: Any) -> None:
    await runner._store.set_owed_again(work.id, generation=work.generation, owed=True)
    await runner._repark(work, seconds=None, waiting_for=ACCESS_UNAVAILABLE)


def closing(ledger: list[dict[str, Any]], *, may: bool = True) -> tuple[bool, bool]:
    """What is left to do for the mark of a turn that ends: take the 👀 away, and put the ⚠️ where
    it `may` stand and nothing was said, or may have been. One 👀, a ⚠️ and what is taken back are
    marks; every other act that was begun is an answer."""
    begun = [act for act in ledger if act["state"] in _BEGUN]
    marks = [(act["request"].get("emoji"), bool(act["request"].get("remove")), act["state"])
             for act in begun if act["op"] == "react"]
    put = [emoji for emoji, removed, _ in marks if not removed]
    if ACK not in put:
        return False, False
    put.remove(ACK)
    answered = len(marks) < len(begun) or any(emoji != GAVE_UP for emoji in put)
    return ((ACK, True, "confirmed") not in marks,
            may and not answered and (GAVE_UP, False, "confirmed") not in marks)


def request_of(work: Any) -> EngagementRequest:
    payload = work.payload
    message = message_from_dict(payload["message"])
    return EngagementRequest(
        message=message,
        decision=_decision_from_dict(payload["decision"]), tag_id=payload["tag_id"],
        # Older work rows default to an ordinary tag. What administers is told here and not by the
        # door that took the message, so that no model ever reads it.
        occasion="room_command" if marked_in_the_portal(message)
        else payload.get("occasion", "tag"), message_row_id=payload.get("message_row_id"))


async def end_mark(runner: Any, work: Any) -> None:
    """Before a turn ends without a known answer, close the mark it left on the message: ⚠️ where
    nothing was said, and none where something may have been. A turn that has ended may put none,
    and one whose mark is closed never runs again, so that is kept first."""
    owner = f"w-{work.id}"
    try:
        if not any(closing(await runner._store.owner_actions("work", owner))):
            return
        if not await note(runner, work, False):
            return
        request = request_of(work)
        may = not await runner._ingest.withdrawn(request.message, request.message_row_id) and (
            runner._access is None or bool(await ReplyAccess.of_sender(
                runner._access, request.message, runner._metrics).ask()))
        ledger = await runner._store.owner_actions("work", owner)  # last: a send may just have left
        clear, gave_up = closing(ledger, may=may)
        await runner._engagement.end_mark(
            request, runner._adapters[work.platform].bind_owner(
                ActionOwner("work", owner, work.generation),
                after=1 + max(int(act["action_id"].rsplit(":", 1)[1]) for act in ledger)),
            clear=clear, gave_up=gave_up)
    except Exception as error:  # noqa: BLE001 — the turn ends whatever becomes of its mark
        log.warning("work %s: its mark was not closed (%s)", work.id, type(error).__name__)


async def _skip(
    runner: Any, work: Any, why: str, request: EngagementRequest, marked: Any,
) -> bool:
    """End the turn unanswered, its mark taken back on the adapter that placed one."""
    if marked is not None:
        await runner._engagement.take_mark_back(request, marked)
    await runner._finish(work, "intentional_skip", {"admission": why})
    return False


async def may_run(runner: Any, work: Any, request: EngagementRequest, adapter: Any) -> bool:
    """Whether the claimed turn may run. When not, it has been ended or put back. One that ran or
    waited before may have lost its message meanwhile. A portal turn was asked about before it took
    its slot."""
    ran = owed_again(work)
    if ((ran or work.attempts or (work.result or {}).get("waiting_for"))
            and await runner._ingest.withdrawn(request.message, request.message_row_id)):
        return await _skip(runner, work, "message_deleted", request, adapter if ran else None)
    if not ran:
        return True
    if work.platform != PORTAL and runner._access is not None:
        allowed = await ReplyAccess.of_sender(
            runner._access, request.message, runner._metrics).ask()
        if allowed is None:
            await runner._repark(work, seconds=None, waiting_for=ACCESS_UNAVAILABLE)
            return False
        if not allowed:
            return await _skip(runner, work, "sender_not_allowed", request, adapter)
    return True
