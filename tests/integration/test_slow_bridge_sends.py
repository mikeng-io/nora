"""An act that takes longer than Nora waits for its first answer: she asks its record on, and no act
that has not ended is ever told as one that did not go out."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from nora.agent.guards import Deliverer
from nora.domain.actions import ActionOwner
from nora.domain.models import ConversationTarget, DeliveryStatus
from nora.domain.ports import Mention, OutboundAttachment
from nora.infra.sql.record_store import SqlRecordStore
from nora.obs.metrics import Metrics
from nora.platform.bridge import calls, client
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint
from nora.platform.bridge.contract import MAX_ATTACHMENTS, MAX_TEXT_MARKS
from tests.bridge_worlds import GOOD, ROOMS, WORLDS, World
from tests.unit.test_engagement_deliver import _doctrine

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def impatient(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calls, "_SUBMIT_SECONDS", 0.3)
    monkeypatch.setattr(client, "_ASK_AGAIN_SECONDS", 0.05, raising=False)


@pytest.fixture
def patient(impatient: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """For an act whose first answer says it all: a slow machine is no slow bridge."""
    monkeypatch.setattr(calls, "_SUBMIT_SECONDS", 20)


def _nora(world: World, address: str) -> tuple[BridgeAdapter, Deliverer]:
    adapter = BridgeAdapter(world.platform, BridgeEndpoint(address, GOOD))
    return adapter, Deliverer(
        store=SqlRecordStore(world.engine), adapter=adapter,
        target=ConversationTarget(world.platform, ROOMS[world.platform], "group"),
        doctrine=_doctrine(), canary="CANARY", tag_id="tag-1", nora_sender_id="nora",
        message_cap=5, audience="tag", metrics=Metrics())


@pytest.mark.parametrize("platform", sorted(WORLDS))
async def test_a_slow_send_is_told_as_sent_when_its_answer_comes(
    platform: str, clean_pg_url: str, tmp_path: Path,
) -> None:
    async with WORLDS[platform](clean_pg_url, tmp_path) as world:
        adapter, nora = _nora(world, await world.start())
        world.outside.loses_next = True
        send = asyncio.create_task(nora.deliver("hello"))
        await asyncio.sleep(0.8)
        still = not send.done()
        world.outside.ended.set()  # the platform answers at last
        sent = await send
        await adapter.close()
        assert (still, sent, nora.last_outcome) == (True, True, "sent")
        assert world.outside.effects == 1


@pytest.mark.parametrize("platform", sorted(WORLDS))
async def test_a_send_that_does_not_end_may_have_arrived(
    platform: str, clean_pg_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(client, "_ACT_SECONDS", 3.0, raising=False)
    async with WORLDS[platform](clean_pg_url, tmp_path) as world:
        adapter, nora = _nora(world, await world.start())
        world.outside.loses_next = True
        assert not await nora.deliver("hello")
        await adapter.close()
        assert (nora.last_outcome, world.outside.effects) == ("send_uncertain", 1)
        async with world.engine.begin() as conn:
            told = (await conn.exec_driver_sql(
                "SELECT delivery_status FROM messages WHERE body = 'hello'")).scalars().all()
        assert told == [DeliveryStatus.UNCERTAIN.value]


async def test_a_slow_reaction_is_asked_on_as_well(clean_pg_url: str, tmp_path: Path) -> None:
    async with WORLDS["discord"](clean_pg_url, tmp_path) as world:
        adapter, _deliverer = _nora(world, await world.start())
        world.outside.loses_next = True
        react = asyncio.create_task(adapter.bind_owner(
            ActionOwner(kind="live_invocation", id=world.line)).react(
                target=ConversationTarget("discord", ROOMS["discord"], "group"), emoji="👍",
                to_author="1", to_timestamp=1, to_message_id="777000111"))
        await asyncio.sleep(0.8)
        still = not react.done()
        world.outside.ended.set()
        assert (still, (await react).ok, world.outside.effects) == (True, True, 1)
        await adapter.close()


@pytest.mark.usefixtures("patient")
async def test_an_act_the_bridge_denies_did_not_go_out(clean_pg_url: str, tmp_path: Path) -> None:
    """It is refused before it is written down, so only the first answer can say so."""
    async with WORLDS["discord"](clean_pg_url, tmp_path) as world:
        adapter, _deliverer = _nora(world, await world.start())
        told = await adapter.bind_owner(ActionOwner(kind="live_invocation", id="999999")).send(
            target=ConversationTarget("discord", ROOMS["discord"], "group"), text="hello")
        await adapter.close()
        assert (told.ok, told.uncertain, world.outside.effects) == (False, False, 0)


@pytest.mark.usefixtures("patient")
async def test_what_a_bridge_refuses_to_read_did_not_go_out(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    files = tuple(OutboundAttachment(content=b"x", media_type="image/png", filename=f"{n}.png")
                  for n in range(MAX_ATTACHMENTS + 1))
    async with WORLDS["discord"](clean_pg_url, tmp_path) as world:
        adapter, _deliverer = _nora(world, await world.start())
        told = await adapter.bind_owner(ActionOwner(kind="live_invocation", id=world.line)).send(
            target=ConversationTarget("discord", ROOMS["discord"], "group"), text="hello",
            attachments=files)
        await adapter.close()
        assert (told.ok, told.uncertain, world.outside.effects) == (False, False, 0)


@pytest.mark.usefixtures("patient")
async def test_a_text_that_names_more_than_a_bridge_takes_still_goes_out(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    many = tuple(Mention(start=2 * n, length=2, recipient="1") for n in range(MAX_TEXT_MARKS + 1))
    async with WORLDS["telegram"](clean_pg_url, tmp_path) as world:
        adapter, _deliverer = _nora(world, await world.start())
        told = await adapter.bind_owner(ActionOwner(kind="live_invocation", id=world.line)).send(
            target=ConversationTarget("telegram", ROOMS["telegram"], "group"),
            text="@x" * len(many), mentions=many)
        await adapter.close()
        assert (told.ok, world.outside.effects) == (True, 1)


@pytest.mark.usefixtures("patient")
@pytest.mark.parametrize("platform", sorted(WORLDS))
async def test_other_words_under_a_spent_id_are_told_as_not_sent(
    platform: str, clean_pg_url: str, tmp_path: Path,
) -> None:
    async with WORLDS[platform](clean_pg_url, tmp_path) as world:
        adapter, _deliverer = _nora(world, await world.start())

        async def _said(text: str) -> tuple[bool, bool, int]:
            told = await adapter.bind_owner(ActionOwner("live_invocation", world.line)).send(
                target=ConversationTarget(platform, ROOMS[platform], "group"), text=text)
            return told.ok, told.uncertain, world.outside.effects

        assert await _said("the first words") == (True, False, 1)
        before = await adapter._calls.operation(f"{world.line}:send:0")
        assert await _said("other words") == (False, False, 1)
        assert await adapter._calls.operation(f"{world.line}:send:0") == before
        assert await _said("the first words") == (True, False, 1)
        await adapter.close()


@pytest.mark.usefixtures("patient")
async def test_a_message_given_before_signal_cli_answers_arrives_once(
    clean_pg_url: str, tmp_path: Path,
) -> None:
    """The first seconds of each release: the bridge answers, and signal-cli is still starting."""
    async with WORLDS["signal"](clean_pg_url, tmp_path) as world:
        adapter, nora = _nora(world, await world.start())
        assert await nora.deliver("the first")
        daemon = world._servers[0]
        port = daemon.addresses[0][1]
        await daemon.cleanup()
        send = asyncio.create_task(nora.deliver("hello"))
        await asyncio.sleep(0.5)
        still = not send.done()
        await world.open_platform(port)
        sent = await send
        await adapter.close()
        assert (still, sent, nora.last_outcome, world.outside.effects) == (True, True, "sent", 2)


@pytest.mark.usefixtures("patient")
async def test_signal_out_of_reach_or_too_soon_is_known_not_to_have_gone_out(
    clean_pg_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with WORLDS["signal"](clean_pg_url, tmp_path) as world:
        adapter, _deliverer = _nora(world, await world.start())

        async def _said() -> tuple[bool, bool, bool, float | None]:
            told = await adapter.bind_owner(
                ActionOwner("live_invocation", await world.pending_line())).send(
                    target=ConversationTarget("signal", ROOMS["signal"], "group"), text="hello")
            return told.ok, told.uncertain, told.retryable, told.retry_after

        async def _too_soon(*_: object) -> tuple[int, str, None]:
            return 429, "17", None

        with monkeypatch.context() as patched:
            patched.setattr(world.bridge.sender, "_rpc", _too_soon)
            assert await _said() == (False, False, True, 17.0)
        await world._servers[0].cleanup()  # signal-cli is gone
        monkeypatch.setattr(client, "_AWAY_SECONDS", 1.0)
        assert await _said() == (False, False, False, None)
        await adapter.close()
        assert world.outside.effects == 0
