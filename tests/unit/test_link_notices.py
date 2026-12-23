"""What Nora tells the holders of a link in private: which account, once, and what it says."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from nora.app.link_notices import DirectNotices
from nora.doctrine.loader import DoctrineStore
from nora.domain.identity import Identifier
from nora.people.app.link_notices import LinkNotices
from nora.testing.fakes import FakeAdapter, FakeRecordStore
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

    def _sender(**adapters: Any) -> LinkNotices:
        return LinkNotices(w.bindings, w.links, DirectNotices(
            adapters=adapters, records=w.records, canary="CANARY-1", metrics=w.metrics,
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
