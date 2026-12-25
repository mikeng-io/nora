"""Nora's `intake` contract, as the wake gate uses it: one `woken_utterance` for each
utterance. It keeps one id through all its attempts, so Nora takes the words in once,
however often an answer is lost. No log line holds the words.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime
from uuid import uuid4

import aiohttp

log = logging.getLogger("wakegate.intake")

#: Seconds before each further attempt. Words that come later than this answer nobody.
RETRY_AFTER_S = (0.5, 1.0, 2.0, 4.0, 8.0)
_ATTEMPT_S = 5.0
#: The most words the contract takes.
_MAX_WORDS = 8000


@dataclass(frozen=True)
class Heard:
    """What somebody said after her name, and where."""

    guild_id: str
    channel_id: str
    user_id: str
    words: str
    heard_at: datetime
    id: str = field(default_factory=lambda: uuid4().hex)


def _operation(heard: Heard) -> dict[str, str]:
    return {
        "id": heard.id, "kind": "woken_utterance", "subject": heard.guild_id,
        "platform": "discord", "voice_room": heard.channel_id, "account": heard.user_id,
        "words": heard.words[:_MAX_WORDS], "heard_at": heard.heard_at.isoformat(),
    }


async def _attempt(
    session: aiohttp.ClientSession, url: str, credential: str, body: dict[str, str],
) -> tuple[str, str | None]:
    """One attempt: the outcome, `unanswered` or `refused`, and what explains it."""
    try:
        async with session.post(
            url, json=body, headers={"Authorization": f"Bearer {credential}"},
            timeout=aiohttp.ClientTimeout(total=_ATTEMPT_S),
        ) as response:
            try:
                said = await response.json(content_type=None)
            except ValueError:
                said = None
            outcome = said.get("outcome") if isinstance(said, dict) else None
            if outcome in ("uncertain", "unavailable") or (
                    outcome is None and response.status >= 500):
                return "unanswered", f"http {response.status}"
            if outcome is None:
                return "refused", f"http {response.status}"
            return str(outcome), (said.get("payload") or {}).get("reason")
    except (TimeoutError, aiohttp.ClientError) as exc:
        return "unanswered", type(exc).__name__


async def tell_nora(
    session: aiohttp.ClientSession, *, nora_url: str, credential: str, heard: Heard,
) -> str:
    """`complete` when she has taken it in, else the last outcome. It asks again, under the
    same id, only while nobody can say whether she has it. Never raises but on shutdown."""
    url, body = nora_url.rstrip("/") + "/v1/intake/operations", _operation(heard)
    outcome, why = await _attempt(session, url, credential, body)
    for delay in RETRY_AFTER_S:
        if outcome != "unanswered":
            break
        await asyncio.sleep(delay)
        outcome, why = await _attempt(session, url, credential, body)
    if outcome != "complete":
        log.warning("utterance %s was not taken in: %s (%s)", heard.id, outcome, why)
    return outcome
