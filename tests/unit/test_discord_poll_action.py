"""The Discord bridge's poll action: Discord's limits checked before the REST call, an unsure
answer kept uncertain, and her confirmed poll captured under the object and answer ids that
members' votes carry."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from nora.domain.models import ConversationTarget
from nora.domain.ports import SendResult
from nora.platform.discord.observation_parser import parse_discord_poll_vote
from nora.platform.discord.poll_action import create_poll

TARGET = ConversationTarget("discord", "900/100", "group", thread="555")
MESSAGE_ID = "1300000000000000000"


class _Sender:
    def __init__(self, result: SendResult, body: dict[str, Any]) -> None:
        self.result, self.body = result, body
        self.posted: list[tuple[ConversationTarget, dict]] = []

    async def poll(self, target, message, *, request_id=""):
        self.posted.append((target, message))
        return self.result, self.body


def _bridge(result: SendResult, body: dict[str, Any] | None = None) -> Any:
    emitted: list[tuple[Any, str]] = []

    async def emit(obs, *, upstream, trace=None):
        emitted.append((obs, upstream))
        return True

    return SimpleNamespace(
        _sender=_Sender(result, body or {}), _account_key="acct", self_id="42",
        _capture_lock=asyncio.Lock(), _emit_observation=emit, emitted=emitted)


def _request(**over: Any) -> dict[str, Any]:
    return {"question": "Movie night?", "options": ["Dune", "Heat"], "multiple": True, **over}


async def test_a_confirmed_poll_is_captured_where_members_votes_land():
    bridge = _bridge(
        SendResult(ok=True, platform_message_id=MESSAGE_ID, timestamp=1),
        {"id": MESSAGE_ID, "poll": {"answers": [
            {"answer_id": 1, "poll_media": {"text": "Dune"}},
            {"answer_id": 2, "poll_media": {"text": "Heat"}}]}})
    reply = await create_poll(bridge, TARGET, _request(), "w-1:poll:0")

    assert (reply.state, reply.platform_ref) == ("confirmed", MESSAGE_ID)
    [(_, sent)] = bridge._sender.posted
    assert sent["poll"]["allow_multiselect"] is True
    assert [a["poll_media"]["text"] for a in sent["poll"]["answers"]] == ["Dune", "Heat"]
    [(obs, upstream)] = bridge.emitted
    assert upstream == f"own_poll:{MESSAGE_ID}"
    vote = parse_discord_poll_vote(
        SimpleNamespace(guild_id="900", channel_id="555", user_id="7",
                        message_id=MESSAGE_ID, answer_id=2),
        own_id="42", account_key="acct", added=True, room_channel_id="100")
    assert (obs.scope, obs.object_ref) == (vote.scope, vote.object_ref)
    assert dict(obs.payload.options)[vote.payload.option_ref] == "Heat"


async def test_an_unsure_answer_stays_uncertain_and_records_nothing():
    bridge = _bridge(SendResult(ok=False, uncertain=True))
    reply = await create_poll(bridge, TARGET, _request(), "w-1:poll:0")
    assert reply.state == "uncertain"
    assert bridge.emitted == []


async def test_a_poll_past_discords_limits_is_rejected_before_the_call():
    bridge = _bridge(SendResult(ok=True, platform_message_id=MESSAGE_ID))
    reply = await create_poll(bridge, TARGET, _request(options=["x" * 56, "b"]), "w-1:poll:0")
    assert (reply.state, reply.kind) == ("rejected", "bad_request")
    assert bridge._sender.posted == []


async def test_a_capture_failure_keeps_the_posted_poll_confirmed():
    bridge = _bridge(SendResult(ok=True, platform_message_id=MESSAGE_ID, timestamp=1))

    async def broken(obs, *, upstream, trace=None):
        raise RuntimeError("journal down")

    bridge._emit_observation = broken
    reply = await create_poll(bridge, TARGET, _request(), "w-1:poll:0")
    assert (reply.state, reply.platform_ref) == ("confirmed", MESSAGE_ID)
