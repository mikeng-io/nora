"""Signal polls through signal-cli 0.14.7's `sendPollCreate` and `sendPollVote`. The daemon emits no
event for its own sends, so a confirmed poll or vote is handed back to capture as the event a
member's client would have produced, and the parser records it like anyone else's."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import aiohttp

from ...domain.models import ConversationTarget
from ...domain.polls import LIMITS
from ...domain.utf16 import utf16_len
from ..bridge.service import ActionReply
from .send import _sent_timestamp

log = logging.getLogger("nora.signal.poll")

#: The object ref `parse_observations` gives a poll: its author and sent time.
_POLL_REF = re.compile(r"poll:(?!unresolved:)([^:]+):(\d+)\Z")


class SignalPolls:
    """Create and vote, never retried: only a daemon answer with a timestamp is confirmed."""

    def __init__(
        self, base_url: str, *, account: str,
        capture: Callable[[dict[str, Any]], Awaitable[None]],
        ledger: Any, account_key: str, timeout: float = 10.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._account = account
        self._capture = capture
        self._ledger = ledger
        self._account_key = account_key
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    async def __call__(
        self, op: str, target: ConversationTarget, r: Mapping[str, Any], action_id: str,
    ) -> ActionReply:
        if target.conversation_type != "group" or not target.conversation_id:
            return ActionReply("rejected", kind="bad_request", message="polls are group-only")
        if op == "poll":
            return await self._create(target, r, action_id)
        return await self._vote(target, r, action_id)

    async def _create(
        self, target: ConversationTarget, r: Mapping[str, Any], action_id: str,
    ) -> ActionReply:
        question = str(r.get("question") or "")
        options = [str(o) for o in r.get("options") or ()]
        limits = LIMITS["signal"]
        if not question.strip() or not (
                limits.min_options <= len(options) <= limits.max_options) or any(
                not o or utf16_len(o) > limits.option_max for o in options):
            return ActionReply("rejected", kind="bad_request", message="poll outside limits")
        multiple = bool(r.get("multiple"))
        reply, ts = await self._rpc("sendPollCreate", {
            "groupId": target.conversation_id, "question": question, "option": options,
            "noMulti": not multiple}, action_id)
        if ts is not None:
            await self._own(target, ts, {"pollCreate": {
                "question": question, "options": options, "allowMultiple": multiple}})
        return reply

    async def _vote(
        self, target: ConversationTarget, r: Mapping[str, Any], action_id: str,
    ) -> ActionReply:
        poll = str(r.get("poll") or "")
        ref = _POLL_REF.fullmatch(poll)
        chosen = [str(o) for o in r.get("options") or ()]
        if ref is None or not chosen or not all(o.isdigit() for o in chosen):
            return ActionReply("rejected", kind="bad_request", message="unknown poll or option")
        author, poll_ts = ref.group(1), int(ref.group(2))
        indexes = [int(o) for o in chosen]
        # Recipients keep the vote with the highest count, so each vote on a poll counts up.
        count = await self._ledger.vote_count("signal", self._account_key, poll)
        reply, ts = await self._rpc("sendPollVote", {
            "groupId": target.conversation_id, "pollAuthor": author,
            "pollTimestamp": poll_ts, "option": indexes, "voteCount": count}, action_id)
        if ts is not None:
            await self._own(target, ts, {"pollVote": {
                "author": author, "targetSentTimestamp": poll_ts, "optionIndexes": indexes}})
        return reply

    async def _rpc(
        self, method: str, params: dict[str, Any], action_id: str,
    ) -> tuple[ActionReply, int | None]:
        """A 429 is a definite refusal; any other failure may still have been sent."""
        payload = {"jsonrpc": "2.0", "method": method, "params": params, "id": action_id}
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as session,
                session.post(f"{self._base_url}/api/v1/rpc", json=payload) as resp,
            ):
                if resp.status == 429:
                    return ActionReply("rejected", kind="rate_limited", message=method), None
                body = await resp.json() if resp.status == 200 else None
        except Exception as exc:  # noqa: BLE001 — the daemon may have sent before the answer broke
            log.error("%s failed: %s (id=%s)", method, type(exc).__name__, action_id)
            return ActionReply("uncertain", kind="transport", message=type(exc).__name__), None
        ts = _sent_timestamp(body)
        if ts is None:
            log.error("%s unconfirmed (id=%s)", method, action_id)
            return ActionReply("uncertain", kind="unconfirmed", message=method), None
        return ActionReply("confirmed", platform_ref=str(ts), platform_ms=ts), ts

    async def _own(self, target: ConversationTarget, ts: int, data: dict[str, Any]) -> None:
        """Record her confirmed act; a capture failure loses the record, never the act."""
        event = {"envelope": {"source": self._account, "timestamp": ts, "dataMessage": {
            "timestamp": ts, "groupInfo": {"groupId": target.conversation_id}, **data}}}
        try:
            await self._capture(event)
        except Exception:
            log.exception("own poll capture failed (ts=%s)", ts)
