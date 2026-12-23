"""`nora work-door`: Nora waits for nothing and does one piece of recorded work when asked."""

from __future__ import annotations

import ast
import asyncio
import base64
import tomllib
from collections import Counter
from contextlib import suppress
from pathlib import Path

import pytest
import tomli_w

import nora
from nora.__main__ import build_app
from nora.app.bridge_reader import record_intake_event
from nora.app.startup import StartupError
from nora.domain.work_nudges import WorkKind
from nora.infra.sql.work_nudges import nudges_of
from nora.people import OPERATOR_TOKEN_ENV
from nora.platform.bridge.intake import IntakeSettings
from tests.integration.portal_world import Echo
from tests.integration.work_door_world import (
    CREDENTIAL,
    KEY,
    RECOGNISER,
    RECOGNISER_ENV,
    TOKEN,
    Bridge,
    World,
    message,
    states,
    write_config,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def make(tmp_path, monkeypatch, aiohttp_server, clean_pg_url, example_config_path):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    monkeypatch.setenv("NORA_BRIDGE_TOKEN", TOKEN)
    monkeypatch.setenv(RECOGNISER_ENV, RECOGNISER)
    monkeypatch.delenv("NORA_REDIS_URL", raising=False)
    bridge = Bridge()
    url = str((await aiohttp_server(bridge.app())).make_url("")).rstrip("/")

    def world(**changed) -> World:
        return World(write_config(example_config_path, tmp_path, url, changed), bridge,
                     clean_pg_url)

    return world


#: Every place where Nora starts work that runs beside her, whatever the settings turn on.
STARTED_AT_HOME = {
    "heartbeat", "runtime.event_loop_lag_loop", "record_model_forever",
    "deps.proactive_poller.run", "deps.graph_observe.run", "deps.owed_readings.run",
    "runtime.prune_loop", "deps.otp.send_forever", "notice_sender().send_forever",
    "deps.drafts.send_forever", "self._record_revisions", "self._update_last_event_age",
    "self._adopt_pending", "runtime.graph_embed_loop", "deps.wake_poller.run", "activity.run",
    "deps.social_poller.run", "beside.run", "deps.story_expiry.run", "loop.run",
    "runtime.computer_sweep_loop", "runtime.computer_probe_loop", "runtime.debounce_sweep_loop",
    "bridge.run", "bridge.inspect_forever", "record_messages_forever",
    "deps.managed_services.run_reconciliation", "deps.onboarding.run",
    "self.deps.registry.recover_forever",
    # In `nora.app`: what composition starts, and what the parts above start in turn.
    "keep_leases", "compute_poller.run", "_tell_about_lost_jobs", "_presence_preflight",
    "reload_files.run", "_persist_discovered_rooms", "channel_directory.run",
    "summons_consumer.run", "self.run", "supervise_adapter", "computer_sweep_loop",
    "computer_queue_loop", "computer_browser_sweep_loop", "self._engagement.run",
}

#: What then runs, and how many of each, with three bridges and every setting on that needs no
#: service the test lacks: those are managed identity, the computer, cards, recognition and MCP.
RUNS_AT_HOME = Counter({
    "App._adopt_pending": 1, "App._record_revisions": 1, "App._update_last_event_age": 1,
    "BridgeChannelDirectory.run": 1, "BridgeRuntime.inspect_forever": 1, "BridgeRuntime.run": 1,
    "ComputeJobPoller.run": 1, "DigitalActivity._run": 1, "DigitalActivity.run": 1,
    "FetchingLoop.run": 1, "GraphObserve.run": 1, "MediaComprehension.run": 1,
    "OtpService.send_forever": 1, "ProactivePoller.run": 1, "ReloadFiles.run": 1,
    "SmallCopies.run": 1,
    "SocialPerception.run": 1, "SocialPoller.run": 1, "StoryMediaExpiry.run": 1,
    "StreamReader.run": 3, "SummonsConsumer.run": 1, "WakePoller.run": 1,
    "WorkRunner._claim_loop": 5, "WorkRunner.run": 1, "_persist_discovered_rooms": 1,
    "debounce_sweep_loop": 1, "event_loop_lag_loop": 1, "graph_embed_loop": 1, "heartbeat": 1,
    "keep_leases": 1, "prune_loop": 2, "record_messages_forever": 1, "record_model_forever": 1,
    "supervise_adapter": 3,
})


def _named(call: ast.expr) -> str:
    if isinstance(call, ast.Attribute):
        return f"{_named(call.value)}.{call.attr}"
    return f"{_named(call.func)}()" if isinstance(call, ast.Call) else ast.unparse(call)


def _started_in_the_source() -> set[str]:
    source = Path(nora.__file__).parent
    return {_named(node.args[0].func)
            for path in (source / "__main__.py", *(source / "app").glob("*.py"))
            for node in ast.walk(ast.parse(path.read_text()))
            if isinstance(node, ast.Call) and _named(node.func).split(".")[-1] in ("spawn", "loop")
            and node.args and isinstance(node.args[0], ast.Call)}


def _tasks_beside(before: set[asyncio.Task]) -> Counter[str]:
    """What runs beside the test and the connections' own handlers, which wait for a request."""
    running = Counter(task.get_coro().__qualname__ for task in asyncio.all_tasks() - before)
    del running["RequestHandler.start"]
    return running


async def test_a_home_start_still_starts_every_task_it_did(make, monkeypatch, redis_client):
    """A task left out at home raises nothing, so each is named here: a new one is added on
    purpose, and a missing one is a fault."""
    assert _started_in_the_source() == STARTED_AT_HOME
    at = redis_client.connection_pool.connection_kwargs
    monkeypatch.setenv("NORA_REDIS_URL", f"redis://{at['host']}:{at['port']}/0")
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(b"k" * 32).decode())
    for name in ("NORA_OTP_SECRET", "NORA_OTP_API_TOKEN"):
        monkeypatch.setenv(name, "generated" * 5)
    path = make(heartbeat={"enabled": True}, compute={"enabled": True}, otp={"enabled": True},
                subagent={"enabled": True}).config
    cfg = tomllib.loads(path.read_text())
    url = cfg["platforms"]["telegram"]["base_url"]
    for platform in ("signal", "discord"):
        cfg["platforms"][platform].update(enabled=True, mode="bridge", base_url=url)
    cfg["store"]["prune_enabled"] = cfg["memory"]["index"]["embed"] = True
    cfg["social"]["story_expiry_enabled"] = cfg["social"]["poll"]["enabled"] = True
    cfg["social"]["instagram"].update(enabled=True, base_url=url)
    cfg["social"]["instagram"]["summons"].update(enabled=True, handle="noraexample")
    path.write_text(tomli_w.dumps(cfg))
    before = asyncio.all_tasks()
    app = await build_app(path)
    run = asyncio.create_task(app.run())
    before.add(run)
    try:
        with suppress(TimeoutError):
            async with asyncio.timeout(10):
                while _tasks_beside(before) != RUNS_AT_HOME and not run.done():  # noqa: ASYNC110 — which tasks exist is polled state
                    await asyncio.sleep(0.02)
        assert _tasks_beside(before) == RUNS_AT_HOME
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        await app.shutdown()


async def test_it_starts_with_no_redis_and_opens_no_loop_reader_or_listener(make):
    world = make(heartbeat={"enabled": True}, compute={"enabled": True})
    before = asyncio.all_tasks()
    async with world.door() as door:
        deps = door.deps
        assert deps.registry.is_live("telegram") and "signal" not in deps.registry
        assert (deps.bridge_runtime.redis, deps.bridge_runtime.readers) == (None, [])
        # Whatever the test above names would be a task here.
        assert _tasks_beside(before) == Counter()


async def test_at_home_a_bridge_without_redis_still_refuses_to_start(make):
    with pytest.raises(StartupError, match="refusing to start deaf"):
        await build_app(make().config)


@pytest.mark.parametrize("kept", [True, False], ids=["pool", "no kept connection"])
async def test_what_a_bridge_hands_over_is_answered_once_and_a_second_ask_finds_nothing(
    make, tmp_path, kept,
):
    world, model = make(store={"keep_connections": kept}), Echo()
    async with world.door(model) as door:
        store, before = door.deps.bridge_runtime.store, asyncio.all_tasks()
        bridge = IntakeSettings(door.private_url, CREDENTIAL).producer(tmp_path / "journal")
        sent = message(41, "nora hello")
        assert await bridge.enqueue(sent) == ("intake", sent.event_id)
        assert _tasks_beside(before) == Counter()
        await bridge.close()
        for _ in range(2):
            assert await door.work("room", KEY) == {"state": "done"}
            assert world.bridge.said == ["reply-to-nora hello"]
        assert await states(store) == [("ingest", "done"), ("turn", "done")]
    assert model.invocations == 1


@pytest.mark.parametrize("kept", [True, False], ids=["pool", "no kept connection"])
async def test_an_event_has_sent_its_nudge_before_intake_can_answer(make, monkeypatch, kept):
    async with make(store={"keep_connections": kept}).door() as door:
        store, sent = door.deps.bridge_runtime.store, []
        monkeypatch.setattr(nudges_of(store._engine), "send", lambda *nudge: sent.append(nudge))
        # The intake route answers with what this returns, and nothing ran since it returned.
        await record_intake_event(store, message(41, "nora hello"))
        assert sent == [(WorkKind.ROOM, KEY, None)]


async def test_no_read_of_the_private_door_leaves_anything_running(make, monkeypatch):
    monkeypatch.setenv(OPERATOR_TOKEN_ENV, "generated-operator-token")
    async with make().door() as door:
        paths = [route.resource.canonical.replace("{id}", "unknown")
                 for route in door.process.private.app.router.routes() if route.method == "GET"]
        before = asyncio.all_tasks()
        for path in paths:
            async with door.http.get(f"{door.private_url}{path}", headers={
                    "Authorization": "Bearer generated-operator-token"}) as resp:
                # The queues are Redis's, and there is none: unavailable, never empty.
                expected = {503} if path.startswith("/v1/system/queues") else {200, 404}
                assert resp.status in expected, (path, await resp.text())
        assert "/v1/contract" in paths and _tasks_beside(before) == Counter()
