"""What Nora tells the holders of a link in private: which account, once, and what it says."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from nora.app.link_notices import DirectNotices
from nora.doctrine.loader import DoctrineStore
from nora.domain.identity import Identifier
from nora.domain.ports import AdapterHealth, SendResult
from nora.engagement.slots import ConversationSlots
from nora.people.app.link_notices import LinkNotices
from nora.testing.fakes import FakeAdapter
from nora.testing.records import FakeRecordStore
from tests.test_doctrine_loader import write
from tests.web.link_door_helpers import LinkWorld

ADA = Identifier("discord", "user_id", "1001")
BEN = Identifier("signal", "uuid", "b0000001-0000-4000-8000-000000000001")
BEN_PHONE = Identifier("signal", "phone", "+85290000102")
DAN = Identifier("whatsapp", "phone", "+85290000103")


@pytest.fixture
async def world(aiohttp_client: Any, tmp_path: Any) -> LinkWorld:
    """Ben's Signal account asked for the code; Dan's WhatsApp account brought it."""
    w = await LinkWorld().open(aiohttp_client)
    w.ben_account = await w.account("ben", BEN, BEN_PHONE, label="Ben's phone")
    w.dan_account = await w.account("dan", DAN)
    w.ben, w.dan = await w.sign_in("ben", BEN), await w.sign_in("dan", DAN)
    doctrine = tmp_path / "doctrine"
    doctrine.mkdir()
    write(doctrine, "constraints.md", name="guardrails", order=40, body="# Guardrails\nBe kind.")
    w.records, w.signal = FakeRecordStore(), FakeAdapter()
    w.slots = ConversationSlots(maxlen=1, spawn=asyncio.ensure_future)

    def _sender(**adapters: Any) -> LinkNotices:
        return LinkNotices(w.bindings, w.links, DirectNotices(
            adapters=adapters, records=w.records, canary="CANARY-1", metrics=w.metrics,
            slots=w.slots,
            doctrine_store=DoctrineStore(doctrine, canary="CANARY-1", display_name="Nora",
                                         metrics=w.metrics)), clock=w.now)

    w.sender = _sender
    return w


async def test_a_holder_is_told_once_that_a_code_was_brought_and_once_that_it_is_done(world):
    sender = world.sender(signal=world.signal)
    assert (await world.bring(world.ben, world.ben_account, world.dan, world.dan_account))["link"]
    await sender.send_owed()
    await sender.send_owed()
    [(target, brought)] = world.signal.sent
    assert target.conversation_type == "dm" and target.conversation_id in {
        BEN.value, BEN_PHONE.value}
    assert "WhatsApp account «…0103»" in brought and "portal" in brought
    assert DAN.value not in brought and "!!!" not in brought

    await world.approve(world.dan)
    await world.approve(world.ben)
    await sender.send_owed()
    await sender.send_owed()
    assert len(world.signal.sent) == 2
    assert "one identity" in world.signal.sent[1][1]


async def _open(world):
    await world.bring(world.ben, world.ben_account, world.dan, world.dan_account)
    return await world.open_link(world.ben)


async def test_each_holder_is_told_whose_identity_remains_and_what_ends(world):
    whatsapp = FakeAdapter()
    sender = world.sender(signal=world.signal, whatsapp=whatsapp)
    await _open(world)  # Ben was registered first
    await sender.send_owed()
    [(_, stays)], [(_, ends)] = world.signal.sent, whatsapp.sent
    assert "one identity: that of this account." in stays and "second factors" not in stays
    assert "one identity: that of the Signal account «Ben's phone»." in ends
    assert "second factors of this account's own identity then end" in ends

    await world.approve(world.ben)
    await world.approve(world.dan)
    await sender.send_owed()
    assert "own identity had have ended" in whatsapp.sent[1][1]
    assert "ended" not in world.signal.sent[1][1]


async def test_only_a_request_that_a_code_opened_is_told_and_so_is_its_end(world):
    await _open(world)
    [(request_id, link)] = world.links.requests.items()
    world.links.requests[request_id] = replace(link, by_code=False)
    sender = world.sender(signal=world.signal)
    await sender.send_owed()
    await world.approve(world.dan)
    await world.approve(world.ben)
    await sender.send_owed()
    assert world.signal.sent == []


async def test_a_new_holder_of_the_account_is_not_told(world):
    await _open(world)
    account = world.bindings.accounts[world.ben_account]
    world.bindings.accounts[world.ben_account] = replace(account, person_id="dan")
    await world.sender(signal=world.signal).send_owed()
    assert world.signal.sent == []


async def test_a_holder_in_a_conversation_with_her_is_told_once_it_is_over(world):
    await _open(world)
    sender = world.sender(signal=world.signal)
    room = ("signal", BEN.value)
    assert await world.slots.try_acquire(room)
    await sender.send_owed()
    assert world.signal.sent == []
    await world.slots.release_and_dispatch(room)
    world.ahead = timedelta(minutes=1)
    await sender.send_owed()
    [(target, _)] = world.signal.sent
    assert (target.platform, target.conversation_id) == room


class _Delivery:
    """A platform that answers as told; `dies` is a process that ends before the answer."""

    def __init__(self) -> None:
        self.answers: list[bool | str] = []
        self.asked = 0

    async def reaches(self, account: Any, _conversation: str | None = None) -> bool:
        return account.platform == "signal"

    async def deliver(self, _account: Any, _text: str) -> bool:
        self.asked += 1
        answer = self.answers.pop(0)
        if answer == "dies":
            raise asyncio.CancelledError
        return bool(answer)


async def test_a_refused_notice_is_tried_again_later_and_one_that_went_out_never(world):
    await _open(world)
    delivery = _Delivery()
    delivery.answers = [False, False, True]
    sender = LinkNotices(world.bindings, world.links, delivery, clock=world.now)
    asked = []
    for ahead in (0, 1, 6, 12, 17, 30, 600):
        world.ahead = timedelta(seconds=ahead)
        await sender.send_owed()
        asked.append(delivery.asked)
    assert asked == [1, 1, 2, 2, 3, 3, 3]  # after 5 s, then after 10 s more


async def test_a_notice_whose_sender_died_is_never_sent_twice(world):
    await _open(world)
    delivery = _Delivery()
    delivery.answers = ["dies"]
    with pytest.raises(asyncio.CancelledError):
        await LinkNotices(world.bindings, world.links, delivery, clock=world.now).send_owed()
    await LinkNotices(world.bindings, world.links, delivery, clock=world.now).send_owed()
    assert delivery.asked == 1


def _answering(world: LinkWorld, *answers: SendResult | Exception) -> list[Any]:
    """Make Signal answer each send in turn, and return the sends it was given."""
    given: list[Any] = []

    async def _send(**message: Any) -> SendResult:
        given.append(message["text"])
        answer = answers[min(len(given), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    world.signal.send = _send
    return given


@pytest.mark.parametrize(("answer", "sends"), [
    (SendResult(ok=False, retryable=True), 2),  # the platform says that it took nothing
    (SendResult(ok=False, uncertain=True), 1),
    (SendResult(ok=False, retryable=True, uncertain=True), 1),
    (SendResult(ok=False), 1),  # as a send that timed out ends: it may have arrived
    (RuntimeError(f"row for {BEN_PHONE.value}"), 1),
])
async def test_only_what_the_platform_did_not_take_is_sent_again(world, caplog, answer, sends):
    await _open(world)
    given = _answering(world, answer, SendResult(ok=True))
    sender = world.sender(signal=world.signal)
    for seconds in (0, 10, 60):
        world.ahead = timedelta(seconds=seconds)
        await sender.send_owed()
    assert len(given) == sends
    assert BEN_PHONE.value not in caplog.text


async def test_a_platform_that_binds_an_owner_is_heard_too(world):
    await _open(world)
    given = _answering(world, SendResult(ok=False, retryable=True), SendResult(ok=True))
    owners: list[Any] = []

    def _bind(owner: Any) -> FakeAdapter:
        owners.append(owner)
        return world.signal

    root = FakeAdapter()
    root.bind_owner = _bind
    sender = world.sender(signal=root)
    for seconds in (0, 10):
        world.ahead = timedelta(seconds=seconds)
        await sender.send_owed()
    assert len(given) == len(owners) == 2 and root.sent == []


@pytest.mark.parametrize("raises", [False, True])
async def test_a_notice_waits_unclaimed_while_the_platform_is_away(world, raises):
    await _open(world)
    there = world.signal.health

    async def _away() -> AdapterHealth:
        if raises:
            raise RuntimeError("synthetic outage")
        return AdapterHealth(platform="signal", connected=False)

    world.signal.health = _away
    await world.sender(signal=world.signal).send_owed()
    world.signal.health = there
    assert world.signal.sent == []
    await world.sender(signal=world.signal).send_owed()
    assert len(world.signal.sent) == 1


async def test_a_pass_with_nothing_to_send_takes_no_lock(world, monkeypatch):
    await _open(world)
    sender = world.sender(signal=world.signal)
    await sender.send_owed()

    def _locked() -> Any:
        raise AssertionError("an idle pass took the identity lock")

    monkeypatch.setattr(world.bindings, "mutation", _locked)
    await sender.send_owed()
    await world.sender().send_owed()


async def test_what_no_process_holds_stays_owed_until_one_does_and_lapses_after_a_day(world):
    await world.bring(world.ben, world.ben_account, world.dan, world.dan_account)
    await world.approve(world.dan)
    await world.approve(world.ben)
    whatsapp = FakeAdapter()
    await world.sender().send_owed()
    world.ahead = timedelta(hours=2)
    await world.sender(whatsapp=whatsapp).send_owed()
    assert len(whatsapp.sent) == 1 and world.signal.sent == []
    world.ahead = timedelta(days=1, minutes=1)
    await world.sender(signal=world.signal).send_owed()
    assert world.signal.sent == []
