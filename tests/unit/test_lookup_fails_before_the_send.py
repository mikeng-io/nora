"""A direct message whose recipient could not be looked up was never sent: the model is told so, and
the answer still arrives, once."""

from __future__ import annotations

from typing import Any

import pytest

from nora.app import fire as fire_module
from nora.domain.identity import PlatformIdentity
from nora.domain.models import ConversationTarget
from nora.domain.ports import SendResult
from nora.platform.signal.send import SignalSender
from nora.platform.whatsapp.send import WhatsAppSender
from nora.testing import FakeAgentRunner
from tests.unit.test_bridge_dm_recipient import _Wire
from tests.unit.test_fire_path import _fire_path, _job_occasion, _send_turns
from tests.unit.test_fire_path import metrics as metrics
from tests.unit.test_fire_path import persons as persons
from tests.unit.test_poll_tools import _call, _deliverer, _tools
from tests.unit.test_poll_tools import doctrine as doctrine


class _DownOnce:
    def __init__(self) -> None:
        self.asked = 0

    async def __call__(self, _address: str) -> bool:
        self.asked += 1
        if self.asked == 1:
            raise RuntimeError("identity lookup is down")
        return True


class _Direct:
    """Every message goes to a direct chat, whatever room the turn is in."""

    platform = "signal"

    def __init__(self) -> None:
        self.wire = _Wire(dm_gate=_DownOnce())

    async def resolve_identity(self) -> PlatformIdentity:
        return PlatformIdentity(platform="signal", primary="+85200000000")

    async def send(self, *, target: ConversationTarget, **kw: Any) -> SendResult:
        return await self.wire.send(
            target=ConversationTarget("signal", target.conversation_id, "dm"), **kw)


async def test_the_model_is_told_that_nobody_saw_it_and_its_second_try_arrives(doctrine):
    direct = _Direct()
    tools = _tools(_deliverer(doctrine, direct))
    first = await _call(tools, "message_send", text="Dinner is at seven")
    assert first["status"] == "unavailable" and "nobody saw it" in first["note"]
    assert direct.wire.left == []
    assert await _call(tools, "message_send", text="Dinner is at seven") == {"status": "ok"}
    assert direct.wire.left == ["send"]


async def test_a_scheduled_turn_still_delivers_its_words_once(persons, doctrine_store, metrics):
    direct = _Direct()
    path = _fire_path(
        doctrine_store=doctrine_store, persons=persons, metrics=metrics,
        adapter=direct,  # type: ignore[arg-type]
        runner=FakeAgentRunner(_send_turns("The job is ready")),
    )
    assert await path.speak(_job_occasion()) == fire_module.SENT
    assert direct.wire.left == ["send"]
    assert metrics.get("nora_recovered_replies_total", platform="signal") == 1


@pytest.mark.parametrize("sender", [
    lambda gate: SignalSender("http://daemon.invalid", dm_gate=gate),
    lambda gate: WhatsAppSender("http://daemon.invalid", dm_gate=gate),
], ids=["signal", "whatsapp"])
async def test_a_sender_without_a_bridge_says_the_same(sender):
    result = await sender(_DownOnce()).send(
        ConversationTarget("signal", "room-a", "dm"), "Dinner is at seven")
    assert (result.ok, result.uncertain) == (False, False)
