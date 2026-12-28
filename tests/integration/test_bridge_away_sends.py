"""A bridge that is away, as at every release: what surely never reached it is asked again and
arrives once. What was cut after it went out is in doubt, and nobody repeats it."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web

from nora.domain.actions import NeverSentError
from nora.domain.models import ConversationTarget, DeliveryStatus
from nora.domain.ports import OutboundAttachment
from nora.domain.turn_deadline import turn_deadline
from nora.platform.bridge import calls, client
from nora.platform.bridge.client import BridgeAdapter, BridgeEndpoint, BridgeUnavailableError
from nora.platform.bridge.contract import OwnAccountItem
from nora.platform.bridge.service import ActionReply
from nora.subject.platform_bridge import SaidByPlatform, StandInBridge
from tests.bridge_worlds import WORLDS
from tests.integration.test_slow_bridge_sends import _nora
from tests.ports import lease_port
from tests.unit.test_finished_answer import ANSWER, ScriptedModel, _made, _turn

pytestmark = pytest.mark.integration
ROOM = ConversationTarget("signal", "g1", "group")


@pytest.mark.parametrize("platform", sorted(WORLDS))
async def test_a_message_arrives_once_when_its_bridge_was_away_for_three_seconds(
    platform: str, clean_pg_url: str, tmp_path: Path,
) -> None:
    async with WORLDS[platform](clean_pg_url, tmp_path) as world:
        address = await world.start()
        adapter, nora = _nora(world, address)
        await world.end()
        send = asyncio.create_task(nora.deliver("hello"))
        await asyncio.sleep(3)
        still = not send.done()
        await world.start(int(address.rsplit(":", 1)[1]))
        sent = await send
        await adapter.close()
        assert (still, sent, nora.last_outcome) == (True, True, "sent")
        assert world.outside.effects == 1


class _Away:
    """A stand-in bridge at one address, which comes and goes."""

    def __init__(self, **bridge: Any) -> None:
        self.bridge = StandInBridge("signal", SaidByPlatform(OwnAccountItem(
            id="generated-self", name=None, accounts=["generated-self"])), **bridge)
        self.around: list[Any] = []
        self.port = lease_port()
        self._server: web.AppRunner | None = None

    async def come(self) -> None:
        app = self.bridge.app()
        app.middlewares.extend(self.around)
        self._server = web.AppRunner(app, shutdown_timeout=0.05)
        await self._server.setup()
        await web.TCPSite(self._server, "127.0.0.1", self.port, reuse_address=True).start()

    async def go(self) -> None:
        if self._server is not None:
            await self._server.cleanup()

    @property
    def sent(self) -> list[dict[str, Any]]:
        return [act["request"] for act in self.bridge.actions if act["op"] == "send"]


@asynccontextmanager
async def _meets(away: _Away) -> AsyncIterator[BridgeAdapter]:
    adapter = BridgeAdapter(
        "signal", BridgeEndpoint(f"http://127.0.0.1:{away.port}", "synthetic"))
    try:
        yield adapter
    finally:
        await adapter.close()
        await away.go()


async def _nobody_knows(_action: Any) -> ActionReply:
    return ActionReply("uncertain")


@pytest.mark.parametrize("cut", [False, True], ids=["the bridge says so", "cut off"])
async def test_a_send_in_doubt_over_the_contract_is_repeated_by_neither_code_nor_recovery(
    cut: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """The whole turn: she ends with her answer in words, so code sends it for her."""
    monkeypatch.setattr(client, "_AWAY_SECONDS", 0.0)
    away = _Away(**({} if cut else {"reply": _nobody_knows}))

    @web.middleware
    async def cuts(request: web.Request, handler: Any) -> web.StreamResponse:
        answer = await handler(request)
        if cut and away.sent:
            assert away._server is not None and request.transport is not None
            for site in list(away._server.sites):
                await site.stop()  # nobody can say any more how it ended
            request.transport.abort()
        return answer

    away.around.append(cuts)
    await away.come()
    async with _meets(away) as adapter:
        _room, metrics, trace, [row] = await _turn(ScriptedModel(ANSWER), adapter)
    assert len(away.sent) == 1
    assert _made(metrics, "in_doubt") == 1 and trace.outcome != "recovered"
    assert metrics.get("nora_recovered_replies_total") == 0
    assert row.delivery_status is DeliveryStatus.UNCERTAIN
    # Whoever looks for the reason finds which call broke off, and how.
    assert cut is any("its record is asked: POST: " in said for said in caplog.messages)


async def test_an_act_that_the_bridge_did_not_attempt_is_asked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its platform is not signed in yet: the contract's word for that is `unavailable`."""
    monkeypatch.setattr(client, "_ASK_AGAIN_SECONDS", 0.05)
    away, tries = _Away(), []

    @web.middleware
    async def starting(request: web.Request, handler: Any) -> web.StreamResponse:
        if request.path != "/v1/platform/operations":
            return await handler(request)
        tries.append(request.method)
        if len(tries) < 4:
            return web.json_response({"outcome": "unavailable", "payload": None}, status=503)
        return await handler(request)

    away.around.append(starting)
    await away.come()
    async with _meets(away) as adapter:
        assert (await adapter.send(target=ROOM, text="hello")).ok
    assert (len(tries), len(away.sent)) == (4, 1)


async def test_an_answer_in_a_turn_waits_for_a_bridge_that_comes_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(client, "_ASK_AGAIN_SECONDS", 0.05)
    away = _Away()
    await away.come()
    async with _meets(away) as adapter:
        await adapter.resolve_identity()
        await away.go()
        turn = asyncio.create_task(_turn(ScriptedModel(ANSWER), adapter))
        await asyncio.sleep(0.5)
        assert not turn.done()
        await away.come()
        _room, metrics, _trace, _rows = await turn
    assert len(away.sent) == 1 and _made(metrics, "sent") == 1


async def test_a_file_waits_for_the_bridge_with_its_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(client, "_ASK_AGAIN_SECONDS", 0.05)
    away = _Away()
    async with _meets(away) as adapter:
        send = asyncio.create_task(adapter.send(target=ROOM, text="look", attachments=(
            OutboundAttachment(content=b"x", media_type="image/png", filename="a.png"),)))
        await asyncio.sleep(0.2)
        await away.come()
        assert (await send).ok
    assert [len(sent["attachments"]) for sent in away.sent] == [1]


@pytest.mark.parametrize("left", [None, 10.2], ids=["no turn", "a turn that ends soon"])
async def test_a_bridge_that_stays_away_is_a_message_known_not_to_have_gone_out(
    left: float | None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(client, "_ASK_AGAIN_SECONDS", 0.05)
    if left is None:
        monkeypatch.setattr(client, "_AWAY_SECONDS", 0.2)
    async with _meets(_Away()) as adapter, asyncio.timeout(8):
        with turn_deadline(left or 1000.0):
            told = await adapter.send(target=ROOM, text="hello")
    assert (told.ok, told.uncertain) == (False, False)


async def test_a_mistake_of_our_own_is_not_waited_out(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Any] = []

    async def wrong(*request: Any, **_: Any) -> Any:
        asked.append(request)
        raise TypeError("ours")

    monkeypatch.setattr(calls.BridgeCalls, "submit", wrong)
    async with _meets(_Away()) as adapter:
        with pytest.raises(TypeError):
            await adapter.send(target=ROOM, text="hello")
    assert len(asked) == 1


def _no_such_name(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _unknown(*_: Any, **__: Any) -> Any:
        raise socket.gaierror(socket.EAI_NONAME, "not known")

    monkeypatch.setattr(aiohttp.ThreadedResolver, "resolve", _unknown)
    monkeypatch.setattr(aiohttp.connector, "DefaultResolver", aiohttp.ThreadedResolver)


def _no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _never(*_: Any, **__: Any) -> Any:
        await asyncio.Event().wait()

    monkeypatch.setattr(calls, "_CONNECT_SECONDS", 0.05)
    monkeypatch.setattr(aiohttp.TCPConnector, "_create_connection", _never)


@pytest.mark.parametrize(("host", "fault"), [
    ("127.0.0.1", lambda _monkeypatch: None),
    ("bridge.invalid", _no_such_name),
    ("127.0.0.1", _no_answer),
], ids=["refused", "no such name", "no answer to the connection"])
async def test_without_a_connection_nothing_was_sent(
    host: str, fault: Callable[[pytest.MonkeyPatch], None], monkeypatch: pytest.MonkeyPatch,
) -> None:
    fault(monkeypatch)
    async with calls.BridgeCalls(BridgeEndpoint(f"http://{host}:{_Away().port}", "x")) as bridge:
        with pytest.raises(NeverSentError):
            await bridge.submit({"id": "a", "kind": "send"})


async def test_who_she_is_there_stays_known_while_the_bridge_is_away() -> None:
    """Asked before every turn and one-time code, which would end there."""
    away = _Away()
    async with _meets(away) as adapter:
        with pytest.raises(BridgeUnavailableError):
            await adapter.resolve_identity()
        await away.come()
        known = await adapter.bind_owner(None).resolve_identity()
        away.bridge.said.account = None  # up again, and its platform does not know it yet
        assert await adapter.resolve_identity() == known
        await away.go()
        assert await adapter.resolve_identity() == known
        assert await adapter.bind_owner(None).resolve_identity() == known
