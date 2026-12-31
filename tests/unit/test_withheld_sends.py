"""What a person stopped is withheld, never a failed send, whichever way she speaks and
wherever the stop is found: at the recheck, or when the act is reserved after its row."""

from __future__ import annotations

from typing import Any

import pytest

from nora.agent.guards import Deliverer
from nora.domain.models import DeliveryStatus
from nora.domain.ports import OutboundQuote, SendResult
from nora.memory import STOPPED, ActAuthority, ActRefused, act_event, remember_internal
from nora.testing import FakeRecordStore
from tests.unit.test_poll_tools import PHONE, _Bridge, _call, _deliverer, _tools
from tests.unit.test_poll_tools import doctrine as doctrine

KEPT = "The other room settled on four hours, because the spare parts wait at the border."


class _Acts:
    async def run(self, *_args: Any, **_kw: Any) -> None:
        raise ActRefused(STOPPED)


async def _stopped() -> bool:
    raise ActRefused(STOPPED)


async def _say(deliverer: Deliverer) -> Any:
    return await deliverer.deliver("Dinner is at seven")


async def _react(deliverer: Deliverer) -> Any:
    quote = OutboundQuote(ts=1, author_id="someone")
    return await deliverer.react(emoji="👍", row=None, quote=quote)  # type: ignore[arg-type]


async def _poll(deliverer: Deliverer) -> Any:
    return await deliverer.poll(question="Who comes?", options=("Me", "Not me"), multiple=False)


@pytest.mark.parametrize("reserved", [False, True], ids=["recheck", "reservation"])
@pytest.mark.parametrize("speak", [_say, _react, _poll])
async def test_a_stopped_send_is_withheld_and_counts_as_no_failure(doctrine, speak, reserved):
    store = FakeRecordStore()
    if reserved:
        store.delivery_acts = _Acts()  # type: ignore[attr-defined]
    deliverer = _deliverer(doctrine, _Bridge(), store=store, permitted=reserved or _stopped)
    assert await speak(deliverer) in (False, STOPPED)
    assert deliverer.last_outcome == STOPPED and not deliverer.delivered
    assert deliverer.held_texts == () and deliverer.send_unresolved == 0
    rows = [row["delivery_status"] for row in store.rows]
    assert rows == ([DeliveryStatus.WITHHELD] if reserved and speak is not _react else [])
    counted = {key[0] for key in deliverer._metrics.snapshot()}
    assert not counted & {"nora_silent_failures_total", "nora_replies_total"}


async def test_a_vote_or_poll_of_a_stopped_matter_says_who_ended_it(doctrine):
    deliverer = _deliverer(doctrine, _Bridge(), permitted=_stopped)
    assert await deliverer.vote(poll="poll-1", options=("a",)) == STOPPED
    answer = await _call(_tools(deliverer), "poll_create", question="Who comes?",
                         options=["Me", "Not me"])
    assert answer["status"] == "held_for_review" and "stopped the matter" in answer["note"]


class _Answers(_Bridge):
    async def send(self, **_kw: Any) -> SendResult:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.mark.parametrize(("result", "status", "told"), [
    pytest.param(SendResult(ok=False), "unavailable", "do not reword it", id="the-app-refused-it"),
    # Held ends her turn, so no second answer can stand beside one that arrived.
    pytest.param(SendResult(ok=False, uncertain=True), "held_for_review",
                 "may or may not have reached the room", id="it-may-have-arrived"),
    pytest.param(RuntimeError("lost"), "held_for_review",
                 "may or may not have reached the room", id="the-send-raised"),
])
async def test_a_message_that_did_not_surely_go_is_no_guards_refusal(
    doctrine, result, status, told,
):
    tools = _tools(_deliverer(doctrine, _Answers(result)))
    answer = await _call(tools, "message_send", text="Dinner is at seven")
    assert answer["status"] == status and told in answer["note"]


async def test_words_a_guard_stopped_are_still_said_to_be_the_reason(doctrine):
    tools = _tools(_deliverer(doctrine, _Answers()))
    answer = await _call(tools, "message_send", text="CANARY-1")
    assert answer["status"] == "refused" and "guard blocked" in answer["note"]


async def test_a_refusal_says_what_helps_in_the_same_words_whatever_was_hit(doctrine):
    async def refused(text: str) -> dict:
        return await _call(_tools(_deliverer(doctrine, _Answers())), "message_send", text=text)

    instructions, number = await refused("CANARY-1"), await refused(f"Call {PHONE}")
    with act_event("pass-1", ActAuthority("unit")):
        remember_internal(KEPT, "claim:kept")
        kept = await refused(f"By the way: {KEPT}")

    assert instructions == number == kept
    assert "without giving the reason" in kept["note"]


class _ActsDown:
    async def run(self, *_args: Any, **_kw: Any) -> None:
        raise RuntimeError("database down")


async def test_a_send_that_raised_before_the_app_had_it_is_a_plain_failure(doctrine):
    store = FakeRecordStore()
    store.delivery_acts = _ActsDown()  # type: ignore[attr-defined]
    deliverer = _deliverer(doctrine, _Bridge(), store=store)
    assert not await _say(deliverer)
    assert deliverer.last_outcome == "send_failed" and deliverer.send_unresolved == 0
    assert [row["delivery_status"] for row in store.rows] == [DeliveryStatus.FAILED]


async def test_a_send_that_raised_is_recorded_as_uncertain(doctrine):
    store = FakeRecordStore()
    deliverer = _deliverer(doctrine, _Answers(RuntimeError("lost")), store=store)
    assert not await _say(deliverer)
    assert deliverer.last_outcome == "send_uncertain" and deliverer.send_unresolved == 1
    assert [row["delivery_status"] for row in store.rows] == [DeliveryStatus.UNCERTAIN]


class _OutcomeLost:
    """The app takes the message, then the database cannot record how the act ended."""

    async def run(self, _executor: Any, _target: Any, _event: Any, _ordinal: int,
                  invoke: Any, **_kw: Any) -> None:
        assert (await invoke()).ok
        raise RuntimeError("database down")


async def test_a_message_the_app_took_is_told_as_sent_when_its_act_cannot_be_recorded(doctrine):
    """The room has it. Told as in doubt, a person may send the same words again."""
    store = FakeRecordStore()
    store.delivery_acts = _OutcomeLost()  # type: ignore[attr-defined]
    answer = await _call(_tools(_deliverer(doctrine, _Answers(SendResult(ok=True)), store=store)),
                         "message_send", text="Dinner is at seven")
    assert answer == {"status": "ok"}
    assert [row["delivery_status"] for row in store.rows] == [DeliveryStatus.SENT]
