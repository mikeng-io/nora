"""What Nora's client asks for reaches a bridge's ledger in the words its rows always had, so an act
that was recorded before is still the same act when it is sent again."""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp.test_utils import TestServer

from nora.domain.models import ConversationTarget
from nora.domain.ports import LinkPreview, Mention, OutboundQuote, Style, TextStyle
from nora.platform.bridge.calls import BridgeEndpoint
from nora.platform.bridge.client import BridgeAdapter
from nora.subject.platform_bridge import signal_bridge

ROOM = ConversationTarget("signal", "g1", "group", thread="7")
DIRECT = ConversationTarget("signal", "+852111", "dm")
_ROOM = {"kind": "group", "id": "g1", "thread": "7"}
_DIRECT = {"kind": "dm", "id": "+852111", "thread": ""}


async def _recorded(ask: Any) -> tuple[str, dict[str, Any]]:
    bridge = signal_bridge()
    async with TestServer(bridge.app()) as served:
        client = BridgeAdapter("signal", BridgeEndpoint(str(served.make_url("")).rstrip("/"), "t"))
        await ask(client)
        await client.close()
    (action,) = bridge.actions
    return action["op"], action["request"]


@pytest.mark.parametrize(("ask", "op", "request_"), [
    pytest.param(lambda nora: nora.send(
        target=ROOM, text="hello", mentions=(Mention(0, 1, "+852111", handle="ada"),),
        styles=(TextStyle(0, 5, Style.BOLD),), preview=LinkPreview("https://example.invalid", "A"),
        quote=OutboundQuote(1_700_000_000_123, "+852111", "m1")), "send", {
            "target": _ROOM, "text": "hello",
            "mentions": [{"start": 0, "length": 1, "recipient": "+852111", "handle": "ada"}],
            "styles": [{"start": 0, "length": 5, "style": Style.BOLD.value}],
            "preview": {"url": "https://example.invalid", "title": "A", "description": "",
                        "image_data_uri": None},
            "attachments": [],
            "quote": {"ts": 1_700_000_000_123, "author_id": "+852111",
                      "platform_message_id": "m1"}}, id="send"),
    pytest.param(lambda nora: nora.send(target=DIRECT, text="hello"), "send", {
        "target": _DIRECT, "text": "hello", "mentions": [], "styles": [], "preview": None,
        "attachments": [], "quote": None}, id="plain send"),
    pytest.param(lambda nora: nora.react(
        target=ROOM, emoji="👍", to_author="+852111", to_timestamp=1_700_000_000_123), "react", {
            "target": _ROOM, "emoji": "👍", "to_author": "+852111",
            "to_timestamp": 1_700_000_000_123, "to_message_id": "", "remove": False}, id="react"),
    pytest.param(lambda nora: nora.poll(
        target=ROOM, question="Which?", options=("one", "two"), multiple=True), "poll", {
            "target": _ROOM, "question": "Which?", "options": ["one", "two"], "multiple": True},
        id="poll"),
    pytest.param(lambda nora: nora.vote(target=ROOM, poll="poll:a:1", options=("1",)), "vote", {
        "target": _ROOM, "poll": "poll:a:1", "options": ["1"]}, id="vote"),
])
async def test_an_act_is_recorded_in_the_words_it_always_had(
    ask: Any, op: str, request_: dict[str, Any],
) -> None:
    assert await _recorded(ask) == (op, request_)
