"""A turn whose reply waits for access waits as its message does at ingest: put back without
spending an attempt, and asked about before another model call is paid for."""

from __future__ import annotations

from typing import Any

from nora.agent.reply_access import ACCESS_UNAVAILABLE as ACCESS_UNAVAILABLE
from nora.agent.reply_access import ReplyAccess
from nora.domain.lineage import PORTAL
from nora.domain.models import NormalizedMessage


def waited(work: Any) -> bool:
    """Whether this work was last put back because access could not be asked."""
    return (work.result or {}).get("waiting_for") in ("sender_unavailable", ACCESS_UNAVAILABLE)


async def put_back(runner: Any, work: Any) -> None:
    await runner._repark(work, seconds=None, waiting_for=ACCESS_UNAVAILABLE)


async def may_run(runner: Any, work: Any, message: NormalizedMessage) -> bool:
    """Whether the claimed turn may run. When not, it has been ended or put back. A portal turn
    was asked about before it took its slot."""
    if not waited(work) or work.platform == PORTAL or runner._access is None:
        return True
    allowed = await ReplyAccess.of_sender(runner._access, message, runner._metrics).ask()
    if allowed is None:
        await put_back(runner, work)
    elif not allowed and await runner._finish(
            work, "intentional_skip", {"admission": "sender_not_allowed"}):
        await runner._ack(work)
    return bool(allowed)
