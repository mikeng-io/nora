"""A send nobody knows the end of is never told as one that did not go out, and no recovery sends
the same answer again beside it."""

from __future__ import annotations

from typing import Any

import pytest

from nora.agent.relay import UNSENT
from nora.app.fire import relay_occasion
from nora.domain.models import DeliveryStatus
from nora.domain.ports import SendResult
from nora.engagement.stages.deliver import build, nothing_answered
from nora.obs.metrics import Metrics
from nora.policy import Conversation, Policy
from nora.testing import FakeAgentRunner, FakeRecordStore, ScriptedTurn
from tests.test_relay import _FakeFire, _policy, _relay, _send
from tests.unit.test_engagement_deliver import BUDGETS, TARGET, TERMINAL, _doctrine, _FakeAdapter
from tests.unit.test_fire_path import MILES, _fire_path, _FireAdapter
from tests.unit.test_fire_path import metrics as metrics
from tests.unit.test_fire_path import persons as persons


class _Doubtful(_FakeAdapter):
    def __init__(self, end: SendResult | Exception) -> None:
        super().__init__()
        self._end = end

    async def send(self, **kwargs: Any) -> SendResult:  # type: ignore[override]
        self.sent.append((kwargs["target"], kwargs["text"]))
        if isinstance(self._end, Exception):
            raise self._end
        return self._end


@pytest.mark.parametrize("end", [SendResult(ok=False, uncertain=True), ConnectionError("lost")],
                         ids=["it says so", "it raises"])
async def test_an_answer_in_doubt_is_recorded_so_and_no_longer_owed(end) -> None:
    store = FakeRecordStore()
    handle = build(
        store=store, adapter=_Doubtful(end), target=TARGET, doctrine=_doctrine(), canary="C",
        tag_id="t1", nora_sender_id="nora", conversation_id="g1", budgets=BUDGETS,
        terminal=TERMINAL, metrics=Metrics(), audience="tag", composer=None)
    statuses = []
    kept = store.set_delivery_outcome

    async def told(**row: Any) -> None:
        statuses.append(row["status"])
        await kept(**row)

    store.set_delivery_outcome = told
    assert not await handle.deliverer.deliver("hello")
    assert (handle.deliverer.last_outcome, statuses) == (
        "send_uncertain", [DeliveryStatus.UNCERTAIN])
    assert not nothing_answered(handle)


async def test_a_turn_does_not_say_in_prose_what_it_may_have_sent(
    persons, doctrine_store, metrics,
) -> None:
    room = Conversation(platform="signal", ids=frozenset({"conv-1"}), persons=None,
                        label="Friends", primary_id="conv-1", unit="friends")
    adapter = _FireAdapter()
    sent: list[str] = []

    async def send(**kwargs: Any) -> SendResult:
        sent.append(kwargs["text"])
        return SendResult(ok=False, uncertain=True)

    adapter.send = send  # type: ignore[method-assign,assignment]
    path = _fire_path(
        doctrine_store=doctrine_store, persons=persons, metrics=metrics, adapter=adapter,
        runner=FakeAgentRunner([ScriptedTurn(
            tool_calls=[("message_send", {"text": "好"})], final_text="好")]),
        policy=Policy(conversations=(room,), _by_id={("signal", "conv-1"): room}))
    assert await path.speak(relay_occasion(
        destination=room, requester=MILES, text="好", from_platform="discord")) != UNSENT
    assert sent == ["好"]


@pytest.mark.parametrize(("ended", "says"), [
    ("failed_error", "may or may not have reached"), (UNSENT, "Say it didn't send"),
])
async def test_a_relay_in_doubt_is_not_told_as_unsent(ended: str, says: str) -> None:
    relay = _relay(_policy(), fire=_FakeFire(outcome=ended))[0]
    told = await _send(relay)
    assert told["status"] == "unavailable" and says in told["note"]
