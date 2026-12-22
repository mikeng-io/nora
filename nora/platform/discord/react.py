"""Contain reaction failures so decoration cannot interrupt a turn. Use the message ID because a
timestamp loses the snowflake's low bits. Percent-encode emoji because they form a URL path
segment."""

from __future__ import annotations

import logging
from urllib.parse import quote

import aiohttp

from ...domain.models import ConversationTarget
from ...domain.ports import ReactionResult

log = logging.getLogger("nora.discord.react")

DEFAULT_API_BASE = "https://discord.com/api/v10"

# Only the missing emoji code proves retraction. Other 404 codes can mean an unknown channel or
# message.
_UNKNOWN_EMOJI = 10014


async def _error_code(resp) -> int | None:
    """Treat unreadable error bodies as unknown because 404 alone cannot prove removal."""
    try:
        body = await resp.json()
    except Exception:                      # noqa: BLE001 — an unreadable body is just unknown
        return None
    return body.get("code") if isinstance(body, dict) else None


class DiscordReactor:
    def __init__(
        self, token: str, *, base_url: str = DEFAULT_API_BASE, timeout: float = 10.0
    ) -> None:
        self._token = token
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
        """Report a missing message ID as unsupported to distinguish it from a failed attempt."""
        if not to_message_id:
            log.debug("no discord message id to react to; skipping")
            return ReactionResult(ok=False, supported=False)

        # conversation_id is "<guild_id>/<channel_id>"; the endpoint addresses the channel alone, or
        # the thread that holds the message, exactly as `DiscordSender.send` does.
        channel_id = target.thread or target.conversation_id.rsplit("/", 1)[-1]
        url = (
            f"{self._base_url}/channels/{channel_id}/messages/{to_message_id}"
            f"/reactions/{quote(emoji, safe='')}/@me"
        )
        headers = {"Authorization": f"Bot {self._token}"}
        method = "DELETE" if remove else "PUT"
        return await self._request(
            method, url, headers=headers, channel_id=channel_id,
            message_id=to_message_id, remove=remove)

    async def _request(
        self, method: str, url: str, *, headers: dict, channel_id: str,
        message_id: str, remove: bool,
    ) -> ReactionResult:
        """One reaction call against the API — `react` keeps the refusals."""
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as session,
                session.request(method, url, headers=headers) as resp,
            ):
                # 204 is the documented success for both verbs.
                if resp.status == 204:
                    return ReactionResult(ok=True, supported=True)
                # Removing an absent emoji already satisfies retraction before the terminal
                # reaction.
                if remove and resp.status == 404:
                    code = await _error_code(resp)
                    if code == _UNKNOWN_EMOJI:
                        return ReactionResult(ok=True, supported=True)
                    log.warning(
                        "reaction DELETE 404 with code %s (channel=%s, message=%s) "
                        "— the message or channel could not be addressed, which is "
                        "not the same as the reaction already being gone",
                        code, channel_id, message_id,
                    )
                    return ReactionResult(ok=False, supported=True)
                # Skip retries on rate limits because delayed decoration has little value.
                if resp.status == 429:
                    log.warning("reaction rate-limited: HTTP 429 (channel=%s)", channel_id)
                    return ReactionResult(ok=False, supported=True)
                log.warning(
                    "reaction %s returned HTTP %s (channel=%s)", method, resp.status, channel_id
                )
                return ReactionResult(ok=False, supported=True)
        except Exception:
            log.warning("discord reaction failed (channel=%s)", channel_id, exc_info=True)
            return ReactionResult(ok=False, supported=True)
