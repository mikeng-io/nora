"""`nora work-door`: Nora waits for nothing and does one piece of recorded work when asked."""

from __future__ import annotations

import ast
import asyncio
import inspect
import textwrap

import pytest

from nora.__main__ import App, build_app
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


def _tasks_beside(before: set[asyncio.Task]) -> set[str]:
    """What runs beside the test and the connections' own handlers, which wait for a request."""
    return {task.get_coro().__qualname__ for task in asyncio.all_tasks() - before
            } - {"RequestHandler.start"}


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
        assert _tasks_beside(before) == set()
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
        assert "/v1/contract" in paths and _tasks_beside(before) == set()
