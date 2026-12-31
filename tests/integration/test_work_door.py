"""`nora work-door`: Nora waits for nothing and does one piece of recorded work when asked."""

from __future__ import annotations

import ast
import asyncio
import base64
import contextlib
import re
import tomllib
from collections import Counter
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
import tomli_w

import nora
from nora.__main__ import build_app
from nora.app.bridge_reader import record_intake_event
from nora.app.settings import import_settings
from nora.app.startup import StartupError
from nora.domain.audit_log import LANGUAGES, AuditKind, Place, begin
from nora.domain.computer import computer_unit_scope
from nora.domain.usage import measured, observe_stop, usage_of_unit
from nora.domain.work_nudges import WorkKind
from nora.infra.computer import code_interpreter
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.work_nudges import nudges_of
from nora.people import OPERATOR_TOKEN_ENV
from nora.platform.bridge.intake import IntakeSettings
from tests.integration.portal_world import Echo
from tests.integration.work_door_world import (
    CREDENTIAL,
    HERS,
    KEY,
    RECOGNISER,
    RECOGNISER_ENV,
    UNIT,
    Bridge,
    World,
    message,
    open_connections,
    states,
    write_config,
)
from tests.unit.bedrock_wire import made_up_sign_in
from tests.unit.code_interpreter_wire import ARN, CodeInterpreterWire

pytestmark = pytest.mark.integration


@pytest.fixture
async def make(tmp_path, monkeypatch, aiohttp_server, clean_pg_url, example_config_path):
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    monkeypatch.setenv("TELEGRAM_BRIDGE_CREDENTIAL", HERS)
    monkeypatch.setenv(RECOGNISER_ENV, RECOGNISER)
    bridge = Bridge()
    url = str((await aiohttp_server(bridge.app())).make_url("")).rstrip("/")

    def world(**changed) -> World:
        return World(write_config(example_config_path, tmp_path, url, changed), bridge,
                     clean_pg_url)

    return world


#: Every place in the source that starts work beside her, one a line: the file, what it starts and
#: every condition around it. A line changes only when a home start is meant to.
STARTED_AT_HOME = Path(__file__).with_name("home_start_sites.txt")

#: What then runs, and how many of each, with three bridges and every setting on that needs no
#: service the test lacks: those are managed identity, the computer, cards, recognition and MCP.
RUNS_AT_HOME = Counter({
    "Event.wait": 1,  # whether somebody gave her a first model
    "App._adopt_pending": 1, "App._record_revisions": 1, "App._update_last_event_age": 1,
    "AuditLogRecord.give_signs": 1,
    "BridgeChannelDirectory.run": 1, "BridgeRuntime.inspect_forever": 1, "BridgeRuntime.run": 1,
    "ComputeJobPoller.run": 1, "Connecting.run": 1, "DigitalActivity._run": 1,
    "DigitalActivity.run": 1,
    "FetchingLoop.run": 1, "GraphObserve.run": 1, "MediaComprehension.run": 1,
    "OtpService.send_forever": 1, "ProactivePoller.run": 1, "ReloadFiles.run": 1,
    "RoomRounds.run": 1, "SmallCopies.run": 1,
    "SocialPerception.run": 1, "SocialPoller.run": 1, "StoryMediaExpiry.run": 1,
    "SummonsConsumer.run": 1, "WakePoller.run": 1,
    "WorkRunner._claim_loop": 5, "WorkRunner.run": 1, "_persist_discovered_rooms": 1,
    "debounce_sweep_loop": 1, "event_loop_lag_loop": 1, "graph_embed_loop": 1, "heartbeat": 1,
    "keep_leases": 1, "prune_loop": 5, "record_messages_forever": 1, "record_model_forever": 1,
    "supervise_adapter": 3,
})


def _named(call: ast.expr) -> str:
    if isinstance(call, ast.Attribute):
        return f"{_named(call.value)}.{call.attr}"
    return f"{_named(call.func)}()" if isinstance(call, ast.Call) else ast.unparse(call)


def _starts(call: ast.Call) -> str | None:
    """What this call starts: the work it spawns, or the part it hands the background to."""
    if not call.args:
        return None
    if _named(call.func).split(".")[-1] in ("spawn", "loop") and isinstance(call.args[0], ast.Call):
        return _named(call.args[0].func)
    handed = any(re.fullmatch(r".*\bbackground(\.spawn)?", ast.unparse(arg)) for arg in call.args)
    return _named(call.func) if handed else None


def _sites(node: ast.AST, around: tuple[str, ...] = ()) -> Iterator[str]:
    if isinstance(node, ast.Call) and (started := _starts(node)):
        yield " ".join((started, *around))
    for name, value in ast.iter_fields(node):
        within = around
        if isinstance(node, ast.If) and name in ("body", "orelse"):
            within += (f"{'if' if name == 'body' else 'unless'} {ast.unparse(node.test)}",)
        elif isinstance(node, ast.For) and name == "body":
            within += (f"for each of {ast.unparse(node.iter)}",)
        held = value if isinstance(value, list) else [value]
        for at, child in enumerate(held):
            if isinstance(child, ast.AST):
                yield from _sites(child, within)
            # What follows a guard that returns runs only where the guard did not hold.
            if (isinstance(child, ast.If) and at + 1 < len(held)
                    and isinstance(child.body[-1], ast.Return) and not child.orelse):
                within += (f"unless {ast.unparse(child.test)}",)


def _started_in_the_source() -> str:
    source = Path(nora.__file__).parent
    return "".join(f"{line}\n" for line in sorted(
        f"{path.relative_to(source)}: {site}"
        for path in (source / "__main__.py", *(source / "app").glob("*.py"))
        for site in _sites(ast.parse(path.read_text()))))


def _tasks_beside(before: set[asyncio.Task]) -> Counter[str]:
    """What runs beside the test and the connections' own handlers, which wait for a request."""
    running = Counter(task.get_coro().__qualname__ for task in asyncio.all_tasks() - before)
    del running["RequestHandler.start"]
    return running


async def test_a_home_start_still_starts_every_task_it_did(make, monkeypatch):
    """A task left out at home raises nothing, so each is named here: a new one is added on
    purpose, and a missing one is a fault."""
    from nora.web.v1.services import issue_service_credential

    assert _started_in_the_source() == STARTED_AT_HOME.read_text()
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", base64.b64encode(b"k" * 32).decode())
    for name in ("NORA_OTP_SECRET", "NORA_OTP_API_TOKEN", "NORA_BRIDGE_TOKEN",
                 "SIGNAL_BRIDGE_CREDENTIAL", "DISCORD_BRIDGE_CREDENTIAL"):
        monkeypatch.setenv(name, name * 2)
    for name in ("SIGNAL_BRIDGE_INTAKE_RECOGNISER", "DISCORD_BRIDGE_INTAKE_RECOGNISER",
                 "TELEGRAM_BRIDGE_INTAKE_RECOGNISER"):
        monkeypatch.setenv(name, issue_service_credential()[1])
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


async def test_it_starts_and_opens_no_loop_or_listener(make):
    world = make(heartbeat={"enabled": True}, compute={"enabled": True})
    before = asyncio.all_tasks()
    async with world.door() as door:
        deps = door.deps
        assert deps.registry.is_live("telegram") and "signal" not in deps.registry
        assert deps.bridge_runtime.inspector is None
        # Whatever the test above names would be a task here.
        assert _tasks_beside(before) == Counter()


async def test_at_home_a_bridge_without_an_intake_recogniser_still_refuses_to_start(
    make, monkeypatch,
):
    monkeypatch.delenv("TELEGRAM_BRIDGE_INTAKE_RECOGNISER", raising=False)
    monkeypatch.delenv(RECOGNISER_ENV, raising=False)
    path = make().config
    cfg = tomllib.loads(path.read_text())
    cfg.get("api", {}).pop("services", None)
    path.write_text(tomli_w.dumps(cfg))
    with pytest.raises(StartupError, match="refusing to start deaf"):
        await build_app(path)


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
            assert world.bridge.spoken == ["reply-to-nora hello"]
        assert await states(store) == [("ingest", "done"), ("turn", "done")]
    assert model.invocations == 1


async def test_a_turn_opens_few_connections_and_leaves_none(make):
    """A function may be frozen once it has answered, and each connection costs it 26 ms."""
    world = make(store={"keep_connections": False})
    async with world.door(Echo()) as door:
        engine, opened = door.deps.bridge_runtime.store._engine, []
        await record_intake_event(door.deps.bridge_runtime.store, message(41, "nora hello"))
        sa.event.listen(engine.sync_engine, "connect", lambda conn, _: opened.append(conn))
        assert await door.work("room", KEY) == {"state": "done"}
        # A pool holds 15 at most; without the piece of work this turn opens one for each use.
        assert 0 < len(opened) <= 15
        assert await open_connections(world) == 0


@pytest.mark.parametrize("kept", [True, False], ids=["pool", "no kept connection"])
async def test_an_event_has_sent_its_nudge_before_intake_can_answer(make, monkeypatch, kept):
    async with make(store={"keep_connections": kept}).door() as door:
        store, sent = door.deps.bridge_runtime.store, []
        monkeypatch.setattr(nudges_of(store._engine), "send", lambda *nudge: sent.append(nudge))
        # The intake route answers with what this returns, and nothing ran since it returned.
        await record_intake_event(store, message(41, "nora hello"))
        assert sent == [(WorkKind.ROOM, KEY, None)]


async def test_a_rented_computer_ends_with_the_work_it_was_rented_for(
        make, monkeypatch, tmp_path):
    made_up_sign_in(monkeypatch, tmp_path)
    aws = CodeInterpreterWire(tmp_path)
    monkeypatch.setattr(code_interpreter, "interpreter_client", lambda *_, **__: aws.client())
    async with make(computer={"enabled": True, "code_interpreter": {"arn": ARN}}).door() as door:
        computer, scope = door.deps.computer, computer_unit_scope(UNIT)

        async def turn(_kind, _key):
            ran = await computer.run(scope=scope, command="echo 3", timeout_s=5)
            assert (ran.stdout, len(aws.live)) == ("3\n", 1)

        monkeypatch.setattr(door.deps.bridge_runtime.runner, "look", turn)
        assert (await door.work("room", KEY))["state"] == "done"
        assert (aws.live, len(aws.stopped)) == ({}, 1)


async def test_what_a_stop_breaks_off_is_left_to_a_restart(make, monkeypatch):
    world, under_way = make(), asyncio.Event()
    kind = AuditKind("garden.watered", dict.fromkeys(LANGUAGES, "Watered"), (6003, 99))

    async def turn(_kind, _key):
        going_on = begin(kind, Place(), actor="service")
        try:
            with usage_of_unit(UNIT), measured("talking", "made-up-model"):
                under_way.set()
                await asyncio.Event().wait()
        finally:
            going_on.end("failure", "stopped")

    async with contextlib.AsyncExitStack() as opened:
        with observe_stop(asyncio.Event()):  # as a process begins; it is shut down outside of it
            door = await opened.enter_async_context(world.door())
        monkeypatch.setattr(door.deps.bridge_runtime.runner, "look", turn)
        asked = asyncio.create_task(door.work("room", KEY))
        await under_way.wait()
    await asyncio.gather(asked, return_exceptions=True)
    engine = create_sql_engine(world.database_url)
    async with engine.connect() as conn:
        ended = (await conn.execute(sa.text(
            "SELECT kind, status_code FROM audit_log ORDER BY id"))).all()
    await engine.dispose()
    assert [tuple(one) for one in ended] == [
        ("garden.watered", "restart"), ("model.call", "restart")]


async def test_it_refuses_the_computer_of_home_whose_jobs_live_in_one_process(make, monkeypatch):
    monkeypatch.setenv("NORA_COMPUTER_TOKEN", "generated")
    with pytest.raises(StartupError, match=r"\[computer\] enabled is true"):
        async with make(computer={"enabled": True}).door():
            pass


async def test_it_refuses_settings_that_nobody_there_would_carry_a_change_of_out(make):
    world = make()
    engine = create_sql_engine(world.database_url)
    await import_settings(engine, world.config, operation_id="generated-import", actor="ash")
    await engine.dispose()
    door = make(settings={"source": "database"}).door()
    with pytest.raises(StartupError, match="the work door starts none"):
        async with door:
            pass


#: What a read asks for that answers nothing without it.
ASKED_WITH = {"/v1/management/usage": {"days": "14"}, "/v1/graph/lessons": {"unit": UNIT}}


async def test_no_read_of_the_private_door_leaves_anything_running(make, monkeypatch):
    monkeypatch.setenv(OPERATOR_TOKEN_ENV, "generated-operator-token")
    async with make().door() as door:
        paths = [route.resource.canonical.replace("{id}", str(uuid4()))
                 for route in door.process.private.app.router.routes() if route.method == "GET"]
        before = asyncio.all_tasks()
        for path in paths:
            asked = ASKED_WITH.get(path, {})
            async with door.http.get(f"{door.private_url}{path}", params=asked, headers={
                    "Authorization": "Bearer generated-operator-token"}) as resp:
                # No queue inspector runs on the work door: unavailable, never empty.
                expected = {503} if path.startswith("/v1/system/queues") else {200, 404}
                assert resp.status in expected, (path, await resp.text())
                assert not asked or (await resp.json())["outcome"] == "ok", path
        assert {"/v1/contract", *ASKED_WITH} <= set(paths) and _tasks_beside(before) == Counter()
