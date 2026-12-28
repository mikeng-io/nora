"""A turn that left nothing but its progress mark runs again: after a stop, after a failure of its
own while attempts remain, and when its reply waits for access, as its message does at ingest, put
back without spending an attempt. Access is asked about before another model call is paid for. The
turn's row says so until just before the first thing that may last; then it never runs again."""

from __future__ import annotations

from typing import Any

from nora.agent.reply_access import ACCESS_UNAVAILABLE as ACCESS_UNAVAILABLE
from nora.agent.reply_access import TIMED_OUT as TIMED_OUT
from nora.agent.reply_access import UNANSWERED as UNANSWERED
from nora.agent.reply_access import ReplyAccess
from nora.domain.lineage import PORTAL
from nora.domain.ports import EngagementRequest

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


def last_try(work: Any) -> bool:
    return bool(work.attempts >= len(_PAUSES))


def after_failure(work: Any) -> tuple[str, float | None]:
    """The state a failure leaves the turn in, and in how many seconds it is due again."""
    if last_try(work):
        return "failed_retained", None
    return "retryable_failure", _PAUSES[work.attempts]


async def note(runner: Any, work: Any, owed: bool) -> bool:
    """Say whether the turn may run again: not, before it does something that may last. False:
    another has the turn."""
    owned: bool = await runner._store.set_owed_again(
        work.id, generation=work.generation, owed=owed)
    return owned


async def put_back(runner: Any, work: Any) -> None:
    await runner._store.set_owed_again(work.id, generation=work.generation, owed=True)
    await runner._repark(work, seconds=None, waiting_for=ACCESS_UNAVAILABLE)


async def _skip(
    runner: Any, work: Any, why: str, request: EngagementRequest, marked: Any,
) -> bool:
    """End the turn unanswered, its mark taken back on the adapter that placed one."""
    if marked is not None:
        await runner._engagement.take_mark_back(request, marked)
    if await runner._finish(work, "intentional_skip", {"admission": why}):
        await runner._ack(work)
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
