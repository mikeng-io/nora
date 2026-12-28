"""A turn that left nothing but its progress mark runs again: after a stop, and when its reply
waits for access, as its message does at ingest, put back without spending an attempt. Access is
asked about before another model call is paid for. The turn's row says so until the moment before
the first thing that may last, and from then on the ledger decides."""

from __future__ import annotations

from typing import Any

from nora.agent.reply_access import ACCESS_UNAVAILABLE as ACCESS_UNAVAILABLE
from nora.agent.reply_access import UNANSWERED as UNANSWERED
from nora.agent.reply_access import ReplyAccess
from nora.domain.lineage import PORTAL
from nora.domain.ports import EngagementRequest

#: What an action in the ledger may be in when it had an effect.
_BEGUN = ("started", "confirmed", "uncertain")


def owed_again(work: Any) -> bool:
    """Whether the turn's row says that it left nothing but a progress mark."""
    return bool((work.result or {}).get("owed_again"))


def has_acted(work: Any, ledger: list[dict[str, Any]]) -> bool:
    """Whether an earlier run may have done what a second one would do twice. A mark put again
    changes nothing; a row that is more than one is believed before the turn's own word."""
    begun = [action for action in ledger if action["state"] in _BEGUN]
    return bool(begun) and not (
        owed_again(work) and all(action["op"] == "react" for action in begun))


async def begins(runner: Any, work: Any) -> bool:
    """Say, before it, that the turn does something that may last. False: another has the turn."""
    owned: bool = await runner._store.set_owed_again(
        work.id, generation=work.generation, owed=False)
    return owned


async def put_back(runner: Any, work: Any) -> None:
    await runner._store.set_owed_again(work.id, generation=work.generation, owed=True)
    await runner._repark(work, seconds=None, waiting_for=ACCESS_UNAVAILABLE)


async def may_run(runner: Any, work: Any, request: EngagementRequest, adapter: Any) -> bool:
    """Whether the claimed turn may run. When not, it has been ended or put back. A portal turn
    was asked about before it took its slot."""
    if not owed_again(work):
        return True
    if work.platform != PORTAL and runner._access is not None:
        allowed = await ReplyAccess.of_sender(
            runner._access, request.message, runner._metrics).ask()
        if allowed is None:
            await runner._repark(work, seconds=None, waiting_for=ACCESS_UNAVAILABLE)
            return False
        if not allowed:
            await runner._engagement.take_mark_back(request, adapter)
            if await runner._finish(
                    work, "intentional_skip", {"admission": "sender_not_allowed"}):
                await runner._ack(work)
            return False
    return True
