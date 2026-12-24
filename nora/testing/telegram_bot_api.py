"""Serve the Telegram Bot API over aiohttp so the bridge's real client runs against it.

It answers wrong calls the way the server does. An update is confirmed only by a later
`getUpdates` with a higher offset. `drop_next_send` performs the send, then severs the
connection. Values are generated, never real ids, names or tokens."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

from aiohttp import web


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


class FakeBotApi:
    def __init__(self, *, token: str, bot_id: int = 7000000001, username: str = "nora_test_bot",
                 can_read_all_group_messages: bool = False) -> None:
        self.token = token
        self.bot = {"id": bot_id, "is_bot": True, "first_name": "Nora", "username": username}
        self.can_read_all_group_messages = can_read_all_group_messages
        self.calls: list[str] = []
        self.sent: list[dict[str, Any]] = []
        self.offsets: list[int | None] = []
        self.webhook_url = ""
        self.refuse_next: list[tuple[int, str, int | None]] = []  # code, description, retry_after
        self.drop_next_send = 0
        self.chats: dict[int, dict[str, Any]] = {}
        self.topics: dict[int, set[int]] = {}
        self.opened_private: set[int] = set()
        self.known: set[tuple[Any, Any]] = set()  # (chat id, message id) the chat holds
        self._pending: list[dict[str, Any]] = []
        self._next_update = 900000001
        self._next_message: dict[int, int] = {}
        self._arrived = asyncio.Event()
        self._open_poll: asyncio.Future[None] | None = None

    # ---- world -----------------------------------------------------------

    def add_chat(self, chat: dict[str, Any], *, topics: Iterable[int] = ()) -> None:
        self.chats[chat["id"]] = chat
        self.topics[chat["id"]] = set(topics)
        if chat.get("type") == "private":
            self.opened_private.add(chat["id"])

    def push(self, **update: Any) -> int:
        """Queue one update (`message=...`, `channel_post=...`); returns its update_id."""
        uid = self._next_update
        self._next_update += 1
        for value in update.values():
            if isinstance(value, dict) and isinstance(value.get("chat"), dict):
                self.known.add((value["chat"].get("id"), value.get("message_id")))
        self._pending.append({"update_id": uid, **update})
        self._arrived.set()
        return uid

    def message_id(self, chat_id: int) -> int:
        self._next_message[chat_id] = self._next_message.get(chat_id, 100) + 1
        return self._next_message[chat_id]

    @property
    def pending_ids(self) -> list[int]:
        return [u["update_id"] for u in self._pending]

    # ---- server ----------------------------------------------------------

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", self._dispatch)
        return app

    @staticmethod
    def _error(code: int, description: str, retry_after: int | None = None) -> web.Response:
        body: dict[str, Any] = {"ok": False, "error_code": code, "description": description}
        if retry_after is not None:
            body["parameters"] = {"retry_after": retry_after}
        return web.json_response(body, status=code)

    async def _dispatch(self, request: web.Request) -> web.Response:
        head, _, method = request.match_info["path"].partition("/")
        if not head.startswith("bot") or not method:
            return self._error(404, "Not Found")
        if head[3:] != self.token:
            return self._error(401, "Unauthorized")
        params = await request.json() if request.can_read_body else {}
        self.calls.append(method)
        handler = getattr(self, f"_m_{method}", None)
        if handler is None:
            return self._error(404, "Not Found")
        if self.refuse_next and method != "getMe":
            code, description, retry_after = self.refuse_next.pop(0)
            return self._error(code, description, retry_after)
        response = await handler(params)
        if method == "sendMessage" and response.status == 200 and self.drop_next_send:
            # The message above was recorded: only the answer is lost, on a severed connection.
            self.drop_next_send -= 1
            if request.transport is not None:
                request.transport.abort()
            raise ConnectionResetError("answer lost")
        return response

    @staticmethod
    def _ok(result: Any) -> web.Response:
        return web.json_response({"ok": True, "result": result})

    async def _m_getMe(self, _params: dict[str, Any]) -> web.Response:  # noqa: N802 — Bot API name
        return self._ok({**self.bot, "can_join_groups": True,
                         "can_read_all_group_messages": self.can_read_all_group_messages,
                         "supports_inline_queries": False})

    async def _m_getChat(self, params: dict[str, Any]) -> web.Response:  # noqa: N802
        chat = self.chats.get(params.get("chat_id") or 0)
        return self._ok(chat) if chat else self._error(400, "Bad Request: chat not found")

    async def _m_getUpdates(self, params: dict[str, Any]) -> web.Response:  # noqa: N802
        if self.webhook_url:
            return self._error(409, "Conflict: can't use getUpdates method while webhook is "
                                    "active; use deleteWebhook to delete the webhook first")
        if self._open_poll is not None and not self._open_poll.done():
            self._open_poll.set_result(None)  # the older poll is the one terminated
        poll: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._open_poll = poll
        offset = params.get("offset")
        self.offsets.append(offset)
        if isinstance(offset, int):
            self._pending = [u for u in self._pending if u["update_id"] >= offset]
        allowed = params.get("allowed_updates")
        timeout = float(params.get("timeout") or 0)
        if not self._pending and timeout > 0:
            self._arrived.clear()
            arrived = asyncio.ensure_future(self._arrived.wait())
            await asyncio.wait({arrived, poll}, timeout=timeout,
                               return_when=asyncio.FIRST_COMPLETED)
            arrived.cancel()
        if poll.done():
            return self._error(409, "Conflict: terminated by other getUpdates request; make "
                                    "sure that only one bot instance is running")
        self._open_poll = None
        poll.cancel()
        updates = [u for u in self._pending
                   if (not isinstance(offset, int) or u["update_id"] >= offset)
                   and (not allowed or any(k in allowed for k in u if k != "update_id"))]
        return self._ok(updates[:100])

    async def _m_sendMessage(self, params: dict[str, Any]) -> web.Response:  # noqa: N802
        chat_id, text = params.get("chat_id"), params.get("text")
        if not isinstance(chat_id, int) or chat_id not in self.chats:
            return self._error(400, "Bad Request: chat not found")
        chat = self.chats[chat_id]
        if chat.get("type") == "private" and chat_id not in self.opened_private:
            return self._error(403, "Forbidden: bot can't initiate conversation with a user")
        if not isinstance(text, str) or not text.strip():
            return self._error(400, "Bad Request: message text is empty")
        if _utf16_len(text) > 4096:
            return self._error(400, "Bad Request: message is too long")
        thread = params.get("message_thread_id")
        if thread is not None and thread not in self.topics.get(chat_id, set()):
            return self._error(400, "Bad Request: message thread not found")
        reply = params.get("reply_parameters")
        if (isinstance(reply, dict) and not reply.get("allow_sending_without_reply")
                and (chat_id, reply.get("message_id")) not in self.known):
            return self._error(400, "Bad Request: message to be replied not found")
        message = {"message_id": self.message_id(chat_id), "date": 1767000000,
                   "chat": chat, "from": self.bot, "text": text}
        if thread is not None:
            message.update(message_thread_id=thread, is_topic_message=True)
        self.sent.append({**message, "params": params})
        self.known.add((chat_id, message["message_id"]))
        return self._ok(message)
