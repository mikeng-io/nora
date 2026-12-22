"""Nora's Telegram sends, against a stand-in that answers like the Bot API.

Every outcome the action ledger records is reached the way it really happens:
a refusal Telegram sends, a 429 with its wait, an answer lost after the post
landed, and nothing called at all for an effect the bridge does not offer."""

from __future__ import annotations

import logging
import socket
import traceback
from typing import Any

import pytest
from aiohttp import web

from nora.platform.bridge.client import rate_limit
from nora.platform.bridge.service import action_response
from nora.platform.telegram.bot_api import (
    BotApi,
    BotApiError,
    BotApiUncertainError,
    BotApiUnreachableError,
)
from nora.platform.telegram.send import TEXT_LIMIT, TelegramExecutor, split_text
from nora.testing.telegram_bot_api import FakeBotApi

TOKEN = "7000000001:GENERATEDfakeTokenValue_0123456789abc"  # noqa: S105 — generated
GROUP_ID = -1009000000001
FORUM_ID = -1009000000005


@pytest.fixture
async def fake(aiohttp_server):
    api = FakeBotApi(token=TOKEN)
    api.add_chat({"id": GROUP_ID, "type": "supergroup", "title": "Sample"})
    api.add_chat({"id": FORUM_ID, "type": "supergroup", "title": "Forum", "is_forum": True},
                 topics={77})
    server = await aiohttp_server(api.app())
    api.url = str(server.make_url("")).rstrip("/")
    return api


@pytest.fixture
async def executor(fake):
    bot = BotApi(TOKEN, base_url=fake.url)
    yield TelegramExecutor(bot)
    await bot.close()


def _send(text: str = "hello", *, chat: int = GROUP_ID, **request: Any) -> dict[str, Any]:
    return {"action_id": "a-1", "op": "send",
            "request": {"target": {"id": str(chat), "kind": "group",
                                   "thread": request.pop("thread", "")},
                        "text": text, **request}}


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def test_split_text_keeps_every_chunk_within_the_utf16_limit_and_loses_no_word():
    text = ("😀 " * 3000) + ("詞" * 5000)
    chunks = split_text(text)
    assert len(chunks) > 1
    assert all(0 < _units(c) <= TEXT_LIMIT for c in chunks)
    assert "".join(chunks).replace(" ", "") == text.replace(" ", "")


async def test_long_text_is_several_posts_of_one_act_with_every_handle_in_order(fake, executor):
    text = "\n".join(f"line {i} " + "x" * 90 for i in range(120))
    reply = await executor(_send(text))
    posted = list(fake.sent)
    assert reply.state == "confirmed" and len(posted) > 1
    assert list(reply.platform_refs) == [str(m["message_id"]) for m in posted]
    assert reply.platform_ref == reply.platform_refs[0]
    assert "\n".join(m["text"] for m in posted) == text


async def test_a_reply_quotes_on_the_first_post_and_stays_in_its_forum_topic(fake, executor):
    reply = await executor(_send("x " * 3000, chat=FORUM_ID, thread="77",
                                 quote={"ts": 1, "author_id": "5000000101",
                                        "platform_message_id": "41"}))
    assert reply.state == "confirmed"
    params = [m["params"] for m in fake.sent]
    assert all(p["message_thread_id"] == 77 for p in params)
    assert params[0]["reply_parameters"]["message_id"] == 41
    assert all("reply_parameters" not in p for p in params[1:])


async def test_a_telegram_refusal_is_rejected(fake, executor):
    reply = await executor(_send(chat=-1009999999999))  # a chat the bot is not in
    assert (reply.state, reply.kind) == ("rejected", "refused")
    assert action_response("a-1", reply)["outcome"] == "rejected"


async def test_a_topic_that_does_not_exist_is_refused_not_sent_to_the_room(fake, executor):
    reply = await executor(_send(chat=FORUM_ID, thread="99"))
    assert reply.state == "rejected" and fake.sent == []


async def test_429_is_rejected_and_retryable_after_the_time_telegram_names(fake, executor):
    fake.refuse_next.append((429, "Too Many Requests: retry after 17", 17))
    reply = await executor(_send())
    wire = action_response("a-1", reply)
    assert (wire["state"], wire["outcome"]) == ("rejected", "rejected")
    assert rate_limit(wire["error"]) == (True, 17.0)


@pytest.mark.parametrize(("error", "expected"), [
    ({"kind": "rate_limited", "message": "send refused"}, (True, None)),  # Discord's bridge
    ({"kind": "rate_limited", "message": "retry_after=0"}, (True, 0.0)),
    ({"kind": "send_failed", "message": "send refused"}, (False, None)),
    (None, (False, None)),
])
def test_a_rate_limit_states_a_wait_only_when_the_platform_named_one(error, expected):
    assert rate_limit(error) == expected


async def test_an_answer_lost_after_the_post_is_uncertain_and_never_resent(fake, executor):
    fake.drop_next_send = 1
    reply = await executor(_send())
    assert reply.state == "uncertain"
    assert len(fake.sent) == 1, "the post landed once and was not resent"


async def test_a_later_post_refused_after_one_landed_is_uncertain(fake, executor):
    text = "y " * 3000

    original = fake._m_sendMessage
    calls = {"n": 0}

    async def second_refused(params):
        calls["n"] += 1
        if calls["n"] == 2:
            return fake._error(400, "Bad Request: something")
        return await original(params)

    fake._m_sendMessage = second_refused
    reply = await executor(_send(text))
    assert (reply.state, reply.kind) == ("uncertain", "partial")
    (landed,) = fake.sent
    assert reply.platform_refs == (str(landed["message_id"]),), "the landed post keeps its handle"


@pytest.mark.parametrize("action", [
    {"op": "react", "request": {"target": {"id": str(GROUP_ID)}, "emoji": "👍"}},
    {"op": "edit", "request": {"target": {"id": str(GROUP_ID)}, "text": "x"}},
    {"op": "send", "request": {"target": {"id": str(GROUP_ID)}, "text": "file",
                               "attachments": [{"key": "out-1"}]}},
    {"op": "poll", "request": {"target": {"id": str(GROUP_ID)}, "question": "Hike?",
                               "options": ["Yes", "No"]}},
    {"op": "vote", "request": {"target": {"id": str(GROUP_ID)}, "poll": "poll:1",
                               "options": ["0"]}},
], ids=["react", "edit", "attachments", "poll", "vote"])
async def test_every_other_effect_is_unsupported_before_any_call(fake, executor, action):
    reply = await executor({"action_id": "a-1", **action})
    assert action_response("a-1", reply)["outcome"] == "unsupported"
    assert fake.calls == []


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _every_text(exc: BaseException) -> str:
    """Everything an exception can say: its text, its repr, its chain and its traceback."""
    parts = []
    seen: BaseException | None = exc
    while seen is not None:
        parts += [str(seen), repr(seen), "".join(traceback.format_exception(seen))]
        seen = seen.__cause__ or seen.__context__
    return "\n".join(parts)


async def _redirect_loop(aiohttp_server) -> str:
    """A misbehaving proxy, the fault injector: aiohttp's TooManyRedirects quotes the full URL."""
    async def again(request: web.Request) -> web.Response:
        raise web.HTTPFound(request.path)

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", again)
    return str((await aiohttp_server(app)).make_url("")).rstrip("/")


@pytest.mark.parametrize("failure", ["refused-connection", "severed-answer", "error-answer",
                                     "redirect-loop"])
async def test_the_bot_token_never_appears_in_a_failing_request(fake, failure, caplog,
                                                                 aiohttp_server):
    """The Bot API carries the token in the URL path; aiohttp quotes URLs in its errors."""
    caplog.set_level(logging.DEBUG)
    base = {"refused-connection": f"http://127.0.0.1:{_closed_port()}",
            "redirect-loop": await _redirect_loop(aiohttp_server)}.get(failure, fake.url)
    if failure == "severed-answer":
        fake.drop_next_send = 1
    if failure == "error-answer":
        fake.refuse_next.append((500, "Internal Server Error", None))
    bot = BotApi(TOKEN, base_url=base)
    with pytest.raises(BotApiError) as caught:
        await bot.call("sendMessage", {"chat_id": GROUP_ID, "text": "hi"})
    await bot.close()
    expected = {"refused-connection": BotApiUnreachableError, "redirect-loop": BotApiUncertainError,
                "severed-answer": BotApiUncertainError}.get(failure, BotApiError)
    assert isinstance(caught.value, expected)
    secret = TOKEN.split(":", 1)[1]
    assert secret not in _every_text(caught.value)
    assert caught.value.__context__ is None and caught.value.__cause__ is None
    assert secret not in repr(bot)
    # The stand-in server's own access and error logs are Telegram's side, not the bridge's.
    ours = [r for r in caplog.records if not r.name.startswith(("aiohttp.access",
                                                                 "aiohttp.server"))]
    assert all(secret not in r.getMessage() for r in ours)
