"""A turn whose reply waits for access waits as its message does at ingest: put back without
spending an attempt, and asked about before another model call is paid for. The put-back records
that nothing of the turn but its progress mark has left, which its next run uses up."""

from __future__ import annotations

from typing import Any

from nora.agent.reply_access import ACCESS_UNAVAILABLE as ACCESS_UNAVAILABLE
from nora.agent.reply_access import ReplyAccess
from nora.domain.lineage import PORTAL
from nora.domain.ports import EngagementRequest
from nora.engagement.run_again import UNANSWERED as UNANSWERED


def owed_again(work: Any) -> bool:
    """Whether every action this turn has in the ledger is a progress mark."""
    return bool((work.result or {}).get("owed_again"))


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
    # Used up before the run: from here the ledger speaks for itself again, as after a crash.
    await runner._store.set_owed_again(work.id, generation=work.generation, owed=False)
    return True
