"""A relay's turn says apart that the room certainly heard nothing and that it may have: only the
second ends the asker's draft of the same words."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from nora.agent.relay import UNSENT, failed_as
from nora.app.fire import relay_occasion
from nora.policy import Conversation, Policy
from nora.testing import FakeAgentRunner, ScriptedTurn
from tests.unit.test_fire_path import MILES, _fire_path, _FireAdapter, _send_turns
from tests.unit.test_fire_path import metrics as metrics
from tests.unit.test_fire_path import persons as persons


@pytest.mark.parametrize(("turns", "ok", "outcome"), [
    (_send_turns("The canary is test-canary"), True, UNSENT),
    ([ScriptedTurn(final_text="")], True, UNSENT),
    (_send_turns("好"), False, "failed_error"), (_send_turns("好"), True, "sent"),
], ids=["a guard refused it", "it said nothing", "the platform did not take it", "sent"])
async def test_a_relay_says_when_the_room_certainly_heard_nothing(
    persons, doctrine_store, metrics, turns, ok, outcome,
):
    room = Conversation(platform="signal", ids=frozenset({"conv-1"}), persons=None,
                        label="Friends", primary_id="conv-1", unit="friends")
    path = _fire_path(
        doctrine_store=doctrine_store, persons=persons, metrics=metrics,
        adapter=_FireAdapter(send_ok=ok), runner=FakeAgentRunner(turns),
        policy=Policy(conversations=(room,), _by_id={("signal", "conv-1"): room}))
    assert await path.speak(relay_occasion(
        destination=room, requester=MILES, text="好", from_platform="discord")) == outcome


@pytest.mark.parametrize(("outcome", "kind", "attempted", "told"), [
    ("failed_error", "relay", False, UNSENT), ("failed_error", "relay", True, "failed_error"),
    ("failed_timeout", "relay", False, "failed_timeout"),
    ("failed_error", "compute", False, "failed_error"),
])
def test_only_a_relay_that_tried_nothing_and_ended_by_itself_is_proof(
    outcome, kind, attempted, told,
):
    assert failed_as(outcome, kind, SimpleNamespace(attempted=attempted)) == told
