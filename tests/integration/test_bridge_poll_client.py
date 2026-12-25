"""The app's bridge client for polls and votes: one operation per call, a refusal the platform
cannot make told apart from a failure, and a lost answer read back by its id, never resent."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.domain.actions import ActionOwner
from nora.domain.models import ConversationTarget
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint
from nora.platform.bridge.service import ActionReply
from nora.subject.platform_bridge import StandInBridge
from tests.fixtures.http_sessions import close_http_sessions  # noqa: F401 - autouse

TARGET = ConversationTarget("discord", "900/100", "group", thread="555")


@asynccontextmanager
async def _adapter(app: web.Application) -> AsyncIterator[BridgeAdapter]:
    async with TestServer(app) as server:
        root = BridgeAdapter("discord", BridgeEndpoint(
            str(server.make_url("")).rstrip("/"), "synthetic"))
        try:
            yield root.bind_owner(ActionOwner(kind="work", id="w-9", generation=1))
        finally:
            await root.close()


async def test_a_poll_is_one_action_carrying_the_thread_and_its_confirmed_ref():
    async def reply(_action: Any) -> ActionReply:
        return ActionReply("confirmed", platform_ref="77", platform_ms=5)

    bridge = StandInBridge("discord", reply=reply)
    async with _adapter(bridge.app()) as adapter:
        result = await adapter.poll(target=TARGET, question="Q?", options=("a", "b"),
                                    multiple=True)
    assert (result.ok, result.platform_message_id, result.timestamp) == (True, "77", 5)
    [sent] = bridge.actions
    assert (sent["op"], sent["action_id"]) == ("poll", "w-9:poll:0")
    assert sent["request"] == {"target": {"kind": "group", "id": "900/100", "thread": "555"},
                               "question": "Q?", "options": ["a", "b"], "multiple": True}


async def test_a_vote_the_platform_cannot_make_is_unsupported_not_failed():
    bridge = StandInBridge("discord", offers=frozenset({"send", "poll"}))
    async with _adapter(bridge.app()) as adapter:
        result = await adapter.vote(target=TARGET, poll="poll:77", options=("1",))
    assert (result.ok, result.supported, result.uncertain) == (False, False, False)
    assert bridge.actions == []


@pytest.mark.parametrize("forgets", [False, True])
async def test_a_lost_poll_answer_is_read_back_and_never_resent(forgets: bool):
    """The connection breaks with the poll made, and once with nothing to read back."""
    bridge, asked = StandInBridge("discord"), []

    @web.middleware
    async def loses(request: web.Request, handler: Any) -> web.StreamResponse:
        asked.append((request.method, request.path.rpartition("/")[2]))
        if request.method == "GET" and forgets:
            return web.Response(status=503)
        answer = await handler(request)
        if request.method == "POST":
            assert request.transport is not None
            request.transport.abort()
        return answer

    app = bridge.app()
    app.middlewares.append(loses)
    async with _adapter(app) as adapter:
        result = await adapter.poll(target=TARGET, question="Q?", options=("a", "b"),
                                    multiple=False)
    assert (result.ok, result.uncertain) == ((False, True) if forgets else (True, False))
    assert asked == [("POST", "operations"), ("GET", "w-9:poll:0")]
    assert len(bridge.actions) == 1
