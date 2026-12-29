"""A bridge that is asked to stop, as at every release: what is on the wire ends, nothing that a
platform has given is lost, and an act that is cut off stays in doubt."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import discord
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.obs import bootstrap
from nora.platform.bridge import serving
from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint, NeverSentError
from nora.platform.discord.bridge_app import DiscordBridge
from nora.web.v1.services import Services
from tests.bridge_worlds import GOOD, GROUP, SENDER, WORLDS, SignalWorld, World, act, signal_wrapper
from tests.fakes import TurnOf
from tests.ports import lease_port

pytestmark = pytest.mark.integration
every_platform = pytest.mark.parametrize("platform", sorted(WORLDS))


@pytest.fixture(autouse=True)
def as_in_its_own_process(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(World, "shutdown_seconds", 60.0)


async def _on_the_wire(world: Any) -> None:
    async with asyncio.timeout(20):
        while not world.outside.effects:  # noqa: ASYNC110 — the platform tells nobody
            await asyncio.sleep(0.01)


async def _listens_no_more(where: BridgeEndpoint) -> None:
    host, port = where.base_url.removeprefix("http://").split(":")
    async with asyncio.timeout(20):
        while True:
            try:
                _, writer = await asyncio.open_connection(host, int(port))
            except ConnectionRefusedError:
                return
            except ConnectionResetError:  # it was just closing
                continue
            writer.close()
            await asyncio.sleep(0.01)


@every_platform
@pytest.mark.parametrize("waits", [True, False], ids=["", "its caller has hung up"])
async def test_an_act_on_the_wire_ends_first(
    platform: str, waits: bool, clean_pg_url: str, tmp_path: Path,
) -> None:
    async with WORLDS[platform](clean_pg_url, tmp_path) as world:
        where = BridgeEndpoint(await world.start(), GOOD)
        calls = BridgeCalls(where)
        world.outside.effects, world.outside.loses_next = 0, True
        said = act("send", platform, world.line)
        sending = asyncio.create_task(calls.submit(said))
        await _on_the_wire(world)
        if not waits:
            sending.cancel()
            await asyncio.wait({sending})
        stopping = asyncio.create_task(world.ask_to_stop())
        await _listens_no_more(where)
        assert not stopping.done()
        with pytest.raises(NeverSentError):  # nobody listens, so it may be asked again
            async with BridgeCalls(where) as late:
                await late.submit(act("send", platform, world.line))
        world.outside.ended.set()
        async with asyncio.timeout(20):
            await stopping
        if waits:
            assert (await sending)[0] == "complete"
        await calls.close()
        async with BridgeCalls(BridgeEndpoint(await world.start(), GOOD)) as again:
            assert (await again.operation(said["id"]) or {})["outcome"] == "complete"
        assert world.outside.effects == 1


@every_platform
async def test_an_act_that_does_not_end_is_cut_off_in_doubt(
    platform: str, clean_pg_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(serving, "STOP_SECONDS", 0.3)
    async with (WORLDS[platform](clean_pg_url, tmp_path) as world,
                BridgeCalls(BridgeEndpoint(await world.start(), GOOD)) as calls):
        world.outside.effects, world.outside.loses_next = 0, True
        said = act("send", platform, world.line)
        sending = asyncio.create_task(calls.submit(said))
        await _on_the_wire(world)
        async with asyncio.timeout(20):
            await world.ask_to_stop()
        sending.cancel()
        async with BridgeCalls(BridgeEndpoint(await world.start(), GOOD)) as again:
            assert (await again.submit(said))[0] == "uncertain"
        assert world.outside.effects == 1


class _SignalCli:
    """The child process: asked to end, it hands over what it had taken, and is gone."""

    def __init__(self, daemon: Any, last: dict[str, Any]) -> None:
        self._daemon, self._last, self._gone = daemon, last, asyncio.Event()
        self.asked = False

    def terminate(self) -> None:
        if not self.asked:
            self.asked = True
            self._ending = asyncio.ensure_future(self._end())

    async def _end(self) -> None:
        await self._daemon.emit(self._last)
        await self._daemon.emit(None)
        self._gone.set()

    async def wait(self) -> int:
        await self._gone.wait()
        return 143


async def test_signal_cli_is_there_for_the_last_act_and_what_it_had_taken_is_kept(
    clean_pg_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    wrapper = signal_wrapper()
    (tmp_path / "signal.json").write_text(json.dumps({
        "revision": 1, "enabled": True, "account_key": "acct-1", "rooms": [GROUP],
        "dm_allowed_senders": []}))
    async with SignalWorld(clean_pg_url, tmp_path) as world:
        await world.start()
        child = _SignalCli(world.daemon, {"envelope": {
            "sourceNumber": SENDER, "sourceName": "Sample", "timestamp": 1_766_620_800_000,
            "dataMessage": {"timestamp": 1_766_620_800_000, "message": "the last one",
                            "groupInfo": {"groupId": GROUP, "type": "DELIVER"}}}})

        async def _started(*_args: str) -> _SignalCli:
            return child

        monkeypatch.setattr(wrapper.asyncio, "create_subprocess_exec", _started)
        monkeypatch.setattr(wrapper.memory, "EffectRecorder", lambda _envelope: None)
        port = lease_port()
        running = asyncio.create_task(wrapper.run(replace(world.bridge.cfg, port=port)))
        async with BridgeCalls(BridgeEndpoint(f"http://127.0.0.1:{port}", GOOD)) as calls:
            async with asyncio.timeout(10):
                while True:
                    try:
                        if (await calls.health())["session"]["state"] == "ok":
                            break
                    except Exception:  # noqa: BLE001 — not there yet
                        await asyncio.sleep(0.05)
            world.outside.effects, world.outside.loses_next = 0, True
            sending = asyncio.create_task(calls.submit(act("send", "signal", world.line)))
            await _on_the_wire(world)
            running.cancel()
            await asyncio.sleep(0.3)
            assert not child.asked
            world.outside.ended.set()
            assert (await sending)[0] == "complete"
        async with asyncio.timeout(20):
            await asyncio.wait({running})
        assert child.asked
        assert "the last one" in (tmp_path / "journal.jsonl").read_text()


async def test_what_discord_gave_is_captured_before_its_client_is_closed(
    clean_pg_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    async with WORLDS["discord"](clean_pg_url, tmp_path) as world:
        await world.start()
        bridge = world.bridge

        async def _slowly() -> None:
            async with bridge._capture_lock:
                await asyncio.sleep(0.2)  # a file that is still fetched
                order.append("captured")

        async def _closed() -> None:
            order.append("closed")

        monkeypatch.setattr(bridge._client, "close", _closed)
        capturing = asyncio.create_task(_slowly())
        await asyncio.sleep(0)
        await bridge.close()
        await capturing
    assert order[:2] == ["captured", "closed"]


class _Publisher:
    """A journal publisher that has something left to do when it is told to end."""

    runs = False

    async def run(self) -> None:
        self.runs = True
        try:
            await asyncio.Event().wait()
        finally:
            for _ in range(3):
                await asyncio.sleep(0)
            self.runs = False

    def stop(self) -> None: ...


async def _connects_until_stopped(bridge: DiscordBridge) -> None:
    """One round of the entry: a refused token and `close()`; after a stop, `close()` again."""
    try:
        with contextlib.suppress(discord.LoginFailure):
            await bridge.start()
        await bridge.close()
    except asyncio.CancelledError:
        await bridge.close()
        raise ConnectionAbortedError from None  # so the entry goes on to dispose of its engine


async def test_discords_bridge_ends_whole_in_whatever_turn_it_is_stopped(
    refusing_discord: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(discord.http.Route, "BASE", refusing_discord)
    turn, asked = 1, [True]  # it has begun before turn 2
    while asked == [True]:  # until it had closed before the stop came
        turn, asked = turn + 1, []
        client, publisher = discord.Client(intents=discord.Intents.none()), _Publisher()
        bridge = DiscordBridge(
            services=Services(), account_key="acct-1", client=client, bot_token="made-up",  # noqa: S106
            correlation_key=b"\x22" * 32, projection=dict, publisher=publisher)
        before = asyncio.all_tasks()
        connecting = asyncio.create_task(_connects_until_stopped(bridge))
        with TurnOf(turn, lambda task=connecting, asked=asked: asked.append(task.cancel())):
            await asyncio.wait({connecting})
        assert not connecting.cancelled(), f"stopped in turn {turn}, the second close() broke off"
        stopped = isinstance(connecting.exception(), ConnectionAbortedError)
        assert stopped == (asked == [True]), f"the stop in turn {turn} was swallowed"
        session = client.http._HTTPClient__session
        left = {"publisher": publisher.runs, "session": bool(session) and not session.closed,
                "tasks": asyncio.all_tasks() - before}
        assert not any(left.values()), f"stopped in turn {turn}, there is left: {left}"
    assert turn > 10, "it was never stopped while it closed"


async def test_a_collector_that_never_answers_does_not_hold_the_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = threading.Event()

    class _Away(InMemorySpanExporter):
        def export(self, spans: Any) -> SpanExportResult:
            answers.wait()
            return super().export(spans)

    provider, exporter = TracerProvider(shutdown_on_exit=False), _Away()
    provider.add_span_processor(BatchSpanProcessor(exporter))
    monkeypatch.setattr(bootstrap.trace, "get_tracer_provider", lambda: provider)
    provider.get_tracer("made-up").start_span("one").end()
    stopped, stop = threading.Event(), provider.shutdown
    monkeypatch.setattr(provider, "shutdown", lambda: (stop(), stopped.set()))
    await asyncio.to_thread(bootstrap.end_tracing, within=0.2)
    assert not stopped.is_set(), "it waited until the SDK gave up"
    answers.set()
    async with asyncio.timeout(20):
        while not exporter.get_finished_spans():  # noqa: ASYNC110 — another thread
            await asyncio.sleep(0.01)
