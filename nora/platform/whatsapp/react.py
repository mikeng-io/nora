"""Apply WhatsApp reactions by message ID. A 404 means the target aged out of the bridge cache, so
warn and report a failed attempt on a supported platform. Contain failures because optional
reactions must not cost the reply."""

from __future__ import annotations

import logging

import aiohttp

from ...domain.models import ConversationTarget
from ...domain.ports import ReactionResult
from ...infra.service_auth import service_auth_headers

log = logging.getLogger("nora.whatsapp.react")


class WhatsAppReactor:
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
        """Report a missing stanza ID as unsupported to distinguish it from an attempted
        reaction."""
        if target.conversation_type != "group":
            # Same deny-by-default as send.py — 1:1 rooms are not admitted, and
            # a reaction is a reply-shaped outbound even though it is not a
            # text send. Refuse without an HTTP call.
            log.error("refusing to react in conversation_type=%r (1:1 is "
                      "deny-by-default this phase)", target.conversation_type)
            return ReactionResult(ok=False, supported=False)
        if not to_message_id:
            log.debug("no whatsapp message id to react to; skipping")
            return ReactionResult(ok=False, supported=False)
        payload = {
            "jid": target.conversation_id,
            "message_id": to_message_id,
            "emoji": emoji,
            "remove": remove,
        }
        return await self._post(payload, conversation_id=target.conversation_id)

    async def _post(self, payload: dict, *, conversation_id: str) -> ReactionResult:
        """One POST against the bridge — `react` keeps the refusals."""
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as session,
                session.post(
                    f"{self._base_url}/react", json=payload,
                    headers=service_auth_headers(),
                ) as resp,
            ):
                if resp.status == 200:
                    return ReactionResult(ok=True, supported=True)
                if resp.status == 404:
                    log.warning(
                        "reaction target not in the bridge's recent-message cache "
                        "(conversation=%s) — the message predates it or never landed",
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
