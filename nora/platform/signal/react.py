"""Require the target author. Accept a phone or bare ACI because number privacy can hide the phone.
Preserve the PNI prefix because a bare PNI cannot route. Contain reaction failures."""

from __future__ import annotations

import logging

import aiohttp

from ...domain.models import ConversationTarget
from ...domain.ports import ReactionResult

log = logging.getLogger("nora.signal.react")


class SignalReactor:
    def __init__(self, base_url: str, *, timeout: float = 10.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def react(
        self,
        target: ConversationTarget,
        emoji: str,
        *,
        to_author: str,
        to_timestamp: int,
        remove: bool = False,
        request_id: str = "",
    ) -> ReactionResult:
        """Return failed attempts as supported because the daemon implements reactions."""
        if target.conversation_type != "group":
            log.error("refusing to react in conversation_type=%r (v2 is groups only)",
                      target.conversation_type)
            return ReactionResult(ok=False)
        if not to_author or not to_timestamp:
            log.error("refusing to react without a target author and timestamp "
                      "(conversation=%s, id=%s)", target.conversation_id, request_id)
            return ReactionResult(ok=False)
        payload = {
            "jsonrpc": "2.0",
            "method": "sendReaction",
            "params": {
                "groupId": target.conversation_id,
                "emoji": emoji,
                "targetAuthor": to_author,
                "targetTimestamp": to_timestamp,
                "remove": remove,
            },
            "id": request_id or "nora",
        }
        return await self._rpc(
            payload, target.conversation_id, request_id)

    async def _rpc(
        self, payload: dict, conversation_id: str, request_id: str,
    ) -> ReactionResult:
        """One JSON-RPC POST — `react` keeps the refusals and the payload."""
        conversation_id = conversation_id.replace("\r", "").replace("\n", "")
        request_id = request_id.replace("\r", "").replace("\n", "")
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as session,
                session.post(f"{self._base_url}/api/v1/rpc", json=payload) as resp,
            ):
                if resp.status != 200:
                    log.warning("reaction failed: HTTP %s (conversation=%s, id=%s)",
                                resp.status, conversation_id, request_id)
                    return ReactionResult(ok=False)
                body = await resp.json()
        except Exception as exc:            # noqa: BLE001 — a reaction is decoration
            log.warning("reaction failed: %s (conversation=%s, id=%s)",
                        type(exc).__name__, conversation_id, request_id)
            return ReactionResult(ok=False)
        if isinstance(body, dict) and body.get("error"):
            log.warning("reaction rejected by signal-cli (conversation=%s, id=%s)",
                        conversation_id, request_id)
            return ReactionResult(ok=False)
        return ReactionResult(ok=True)
