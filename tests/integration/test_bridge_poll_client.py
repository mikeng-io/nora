"""The app's bridge client for polls and votes: one action per call, a refusal the platform cannot
make told apart from a failure, and a lost answer read back by action id, never resent."""

from __future__ import annotations

from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.domain.actions import ActionOwner
from nora.domain.models import ConversationTarget
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint
from tests.fixtures.http_sessions import close_http_sessions  # noqa: F401 - autouse

TARGET = ConversationTarget("discord", "900/100", "group", thread="555")


async def _serve(answers: list[Any], readback: dict[str, Any] | None = None):
    """A bridge that answers each POST in turn; an exception answer severs the connection."""
    posts: list[dict[str, Any]] = []
    reads: list[str] = []

    async def post(request: web.Request) -> web.StreamResponse:
        posts.append(await request.json())
        answer = answers[len(posts) - 1]
        if isinstance(answer, Exception):
            raise answer
        return web.json_response(answer)

    async def get(request: web.Request) -> web.Response:
        reads.append(request.match_info["aid"])
        return web.json_response(readback or {}, status=200 if readback else 404)

    app = web.Application()
    app.router.add_post("/v1/actions", post)
    app.router.add_get("/v1/actions/{aid}", get)
    return app, posts, reads


async def _adapter(server: TestServer) -> BridgeAdapter:
    return BridgeAdapter("discord", BridgeEndpoint(
        str(server.make_url("")).rstrip("/"), "synthetic")).bind_owner(
        ActionOwner(kind="work", id="w-9", generation=1))


async def test_a_poll_is_one_action_carrying_the_thread_and_its_confirmed_ref():
    app, posts, _ = await _serve([{"state": "confirmed", "platform_ref": "77",
                                   "platform_ms": 5}])
    async with TestServer(app) as server:
        adapter = await _adapter(server)
        result = await adapter.poll(target=TARGET, question="Q?", options=("a", "b"),
                                    multiple=True)
        await adapter.close()
    assert (result.ok, result.platform_message_id, result.timestamp) == (True, "77", 5)
    [sent] = posts
    assert (sent["op"], sent["action_id"]) == ("poll", "w-9:poll:0")
    assert sent["request"] == {"target": {"kind": "group", "id": "900/100", "thread": "555"},
                               "question": "Q?", "options": ["a", "b"], "multiple": True}


async def test_a_vote_the_platform_cannot_make_is_unsupported_not_failed():
    app, _, _ = await _serve([{"state": "rejected", "outcome": "unsupported"}])
    async with TestServer(app) as server:
        adapter = await _adapter(server)
        result = await adapter.vote(target=TARGET, poll="poll:77", options=("1",))
        await adapter.close()
    assert (result.ok, result.supported, result.uncertain) == (False, False, False)


async def test_a_lost_poll_answer_is_read_back_and_stays_uncertain():
    app, posts, reads = await _serve([ConnectionResetError("answer lost")])
    async with TestServer(app) as server:
        adapter = await _adapter(server)
        result = await adapter.poll(target=TARGET, question="Q?", options=("a", "b"),
                                    multiple=False)
        await adapter.close()
    assert (result.ok, result.uncertain) == (False, True)
    assert len(posts) == 1
    assert reads == ["w-9:poll:0"]
