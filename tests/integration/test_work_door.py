"""`nora work-door`: Nora waits for nothing and does one piece of recorded work when asked."""

from __future__ import annotations

import ast
import asyncio
import inspect
import textwrap

import pytest

from nora.__main__ import App, build_app
from nora.app.startup import StartupError
from tests.integration.portal_world import Echo
from tests.integration.work_door_world import (
    KEY,
    TOKEN,
    Bridge,
    World,
    message,
    record,
    states,
    write_config,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def make(tmp_path, monkeypatch, aiohttp_server, clean_pg_url, example_config_path):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    monkeypatch.setenv("NORA_BRIDGE_TOKEN", TOKEN)
    monkeypatch.delenv("NORA_REDIS_URL", raising=False)
    bridge = Bridge()
    url = str((await aiohttp_server(bridge.app())).make_url("")).rstrip("/")

    def world(**changed) -> World:
        return World(write_config(example_config_path, tmp_path, url, changed), bridge,
                     clean_pg_url)

    return world


#: Every loop, reader and listener `App.run` starts, and the two start-up tasks beside them.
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
}


def _named(call: ast.expr) -> str:
    if isinstance(call, ast.Attribute):
        return f"{_named(call.value)}.{call.attr}"
    return f"{_named(call.func)}()" if isinstance(call, ast.Call) else ast.unparse(call)


def _spawned_by_the_app() -> set[str]:
    source = ast.parse(textwrap.dedent(inspect.getsource(App)))
    return {_named(node.args[0].func) for node in ast.walk(source)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "spawn" and isinstance(node.args[0], ast.Call)
            and "registry.recover_forever" not in ast.unparse(node.args[0])}


async def test_it_starts_with_no_redis_and_opens_no_loop_reader_or_listener(make):
    assert _spawned_by_the_app() == STARTED_AT_HOME
    world = make(heartbeat={"enabled": True}, compute={"enabled": True})
    before = asyncio.all_tasks()
    async with world.door() as door:
        deps = door.deps
        assert deps.registry.is_live("telegram") and "signal" not in deps.registry
        assert (deps.bridge_runtime.redis, deps.bridge_runtime.readers) == (None, [])
        # Whatever the table above names would be a task here, and so would a composed loop. The
        # one task left is the stand-in bridge's own end of the connection.
        running = {task.get_coro().__qualname__ for task in asyncio.all_tasks() - before}
        assert running == {"RequestHandler.start"}


async def test_at_home_a_bridge_without_redis_still_refuses_to_start(make):
    with pytest.raises(StartupError, match="refusing to start deaf"):
        await build_app(make().config)


async def test_a_recorded_message_is_answered_once_and_a_second_ask_finds_nothing(make):
    world, model = make(), Echo()
    async with world.door(model) as door:
        store = door.deps.bridge_runtime.store
        await record(store, message(41, "nora hello"))
        for _ in range(2):
            assert await door.work("room", KEY) == {"state": "done"}
            assert world.bridge.said == ["reply-to-nora hello"]
        assert await states(store) == [("ingest", "done"), ("turn", "done")]
    assert model.invocations == 1
