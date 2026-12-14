"""Use short thread IDs because reactions to long IDs can succeed without appearing. Quote the
message ID as one path segment because it may contain slashes. A 200 succeeds even when confirmation
lags. A checkpoint needs a human. Contain failures so optional reactions cannot interrupt a turn."""

from __future__ import annotations

import logging
import urllib.parse

import aiohttp

from ...domain.models import ConversationTarget
from ...domain.ports import ReactionResult
from ...infra.trace_propagation import propagation_headers

log = logging.getLogger("nora.instagram.react")


def reaction_path(conversation_id: str, message_id: str) -> str:
    """`/threads/{thread_fbid}/messages/{message_id}/reaction`. Each id is
    quoted as ONE path segment, so neither can address a different route."""
    room = urllib.parse.quote(conversation_id, safe="")
    message = urllib.parse.quote(message_id, safe="")
    return f"/threads/{room}/messages/{message}/reaction"


class InstagramReactor:
    def __init__(self, base_url: str, *, timeout: float = 10.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def react(
        self,
        *,
        target: ConversationTarget,
        emoji: str,
        to_message_id: str,
        remove: bool = False,
    ) -> ReactionResult:
        """Treat a missing target message ID as unsupported rather than a failed attempt."""
        if target.conversation_type != "group":
            # Same deny-by-default as send.py — 1:1 rooms are not admitted
            # this phase, and a reaction is a reply-shaped outbound even
            # though it is not a text send. Refuse without an HTTP call.
            log.error("refusing to react in conversation_type=%r (1:1 is "
                      "deny-by-default this phase)", target.conversation_type)
            return ReactionResult(ok=False, supported=False)
        if not to_message_id:
            log.debug("no instagram message id to react to; skipping")
            return ReactionResult(ok=False, supported=False)
        payload = {
            # Include the emoji on removal because the bridge rejects an empty target.
            "emoji": emoji,
            "remove": remove,
        }
        return await self._put(
            payload, target.conversation_id, to_message_id)

    async def _put(
        self, payload: dict, conversation_id: str, message_id: str,
    ) -> ReactionResult:
        """One PUT against the bridge — `react` keeps the refusals."""
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as session,
                session.put(
                    f"{self._base_url}{reaction_path(conversation_id, message_id)}",
                    json=payload, headers=propagation_headers(),
                ) as resp,
            ):
                if resp.status == 200:
                    return ReactionResult(ok=True, supported=True)
                if resp.status == 409:
                    log.error(
                        "reaction refused: instagram session is checkpointed or logged "
                        "out (conversation=%s) — a human has to clear it",
                        conversation_id,
                    )
                    return ReactionResult(ok=False, supported=True)
                log.error("reaction failed: HTTP %s (conversation=%s)",
                          resp.status, conversation_id)
                return ReactionResult(ok=False, supported=True)
        except Exception:
            log.error("reaction failed (conversation=%s)", conversation_id,
                      exc_info=True)
            return ReactionResult(ok=False, supported=True)
