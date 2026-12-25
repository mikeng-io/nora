"""Perform Nora's text sends on Telegram and classify each answer for the durable action ledger.

Once one post of an act has landed, any later failure is `uncertain`, because a resend would
repeat the landed part. Other effects and attachments are `unsupported` before any call.
Mentions, styles and previews degrade to the plain text."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from nora.platform.bridge.contract import RATE_LIMITED
from nora.platform.bridge.service import ActionReply
from nora.platform.refusal import refused

from .bot_api import BotApi, BotApiRefusedError, BotApiUncertainError, BotApiUnreachableError

#: Telegram's limit for one message's text. Counted here in UTF-16 code units, which is never
#: fewer than the characters Telegram counts, so a chunk that fits here fits there.
TEXT_LIMIT = 4096

def _units(ch: str) -> int:
    return 2 if ord(ch) > 0xFFFF else 1


def split_text(text: str, limit: int = TEXT_LIMIT) -> list[str]:
    """Chunks of at most `limit` UTF-16 units, broken at the last line break or space that fits
    and never inside a character. A line break wins over a space. Blank chunks are dropped:
    Telegram refuses empty text."""
    chunks: list[str] = []
    rest = text
    while True:
        used, fit = 0, 0
        for ch in rest:
            if used + _units(ch) > limit:
                break
            used += _units(ch)
            fit += 1
        if fit == len(rest):
            chunks.append(rest)
            break
        cut = rest.rfind("\n", 0, fit)
        if cut <= 0:
            cut = rest.rfind(" ", 0, fit)
        if cut > 0:
            chunks.append(rest[:cut])
            rest = rest[cut + 1:]
        else:
            chunks.append(rest[:fit])
            rest = rest[fit:]
    return [c for c in chunks if c.strip()]


def _int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lstrip("-").isdigit():
        return int(value)
    return None


class TelegramExecutor:
    """The Telegram half of the durable action contract, called only after the ledger reserved
    the action."""

    def __init__(self, api: BotApi) -> None:
        self._api = api

    async def __call__(self, action: Mapping[str, Any]) -> ActionReply:
        request = action.get("request") or {}
        if action.get("op") != "send":
            return ActionReply("rejected", kind="unsupported", message=str(action.get("op")))
        if request.get("attachments"):
            return ActionReply("rejected", kind="unsupported", message="attachments")
        target = request.get("target") or {}
        chat_id = _int(target.get("id"))
        if chat_id is None:
            return ActionReply("rejected", kind="bad_request", message="target")
        chunks = split_text(str(request.get("text") or ""))
        if not chunks:
            return ActionReply("rejected", kind="bad_request", message="empty text")
        thread = _int(target.get("thread"))
        quoted = _int((request.get("quote") or {}).get("platform_message_id"))
        return await self._send(chat_id, chunks, thread=thread, quoted=quoted)

    async def _send(self, chat_id: int, chunks: list[str], *, thread: int | None,
                    quoted: int | None) -> ActionReply:
        refs: list[str] = []
        first_ms: int | None = None
        for i, chunk in enumerate(chunks):
            params: dict[str, Any] = {"chat_id": chat_id, "text": chunk}
            if thread is not None:
                params["message_thread_id"] = thread
            if i == 0 and quoted is not None:
                params["reply_parameters"] = {
                    "message_id": quoted, "allow_sending_without_reply": True}
            try:
                sent = await self._api.call("sendMessage", params)
            except BotApiUncertainError:
                return _landed(refs, first_ms, kind="transport", message="answer lost")
            except (BotApiRefusedError, BotApiUnreachableError) as exc:
                if isinstance(exc, BotApiRefusedError) and not refused(exc.code):
                    return _landed(refs, first_ms, kind="transport",
                                   message=f"telegram {exc.code}")
                if refs:
                    # Part of the act landed: a resend would repeat it.
                    return _landed(refs, first_ms, kind="partial",
                                   message=f"{len(refs)} of {len(chunks)} posts sent")
                return _refusal(exc)
            message_id = sent.get("message_id") if isinstance(sent, dict) else None
            if not isinstance(message_id, int) or message_id <= 0:
                return _landed(refs, first_ms, kind="transport", message="no message id")
            refs.append(str(message_id))
            if first_ms is None and isinstance(sent.get("date"), int):
                first_ms = sent["date"] * 1000
        return ActionReply("confirmed", platform_ref=refs[0], platform_refs=tuple(refs),
                           platform_ms=first_ms)


def _landed(refs: list[str], first_ms: int | None, *, kind: str, message: str) -> ActionReply:
    """An uncertain act, with the handles of the posts that did land."""
    return ActionReply("uncertain", kind=kind, message=message,
                       platform_ref=refs[0] if refs else None, platform_refs=tuple(refs),
                       platform_ms=first_ms)


def _refusal(exc: BotApiRefusedError | BotApiUnreachableError) -> ActionReply:
    if isinstance(exc, BotApiUnreachableError):
        return ActionReply("rejected", kind="unavailable", message="telegram unreachable")
    if exc.code == 429:
        named = "" if exc.retry_after is None else f"retry_after={exc.retry_after:g}"
        return ActionReply("rejected", kind=RATE_LIMITED, message=named)
    return ActionReply("rejected", kind="refused", message=f"telegram {exc.code}")
