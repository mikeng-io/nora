from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from evals.outcome import ERROR, PASS
from evals.runner import _applications
from nora.agent.room import Room
from nora.domain.computer import computer_unit_scope
from nora.domain.computer_tasks import ComputerTask
from nora.subject.bridge_stubs import BridgeStubs
from nora.subject.computer_dependency import EvalComputer
from nora.subject.computer_manifest import ComputerManifest
from nora.subject.environment import IsolatedServices
from nora.subject.obtain import Subject, build_config, obtain
from nora.testing import FakeSandboxRuntime
from tests.contract.test_sandbox_runtime_contract import load_computerd
from tests.integration.subject.eval_runner_support import (
    MILES,
    ROOM,
    GeneratedModel,
    case,
    check,
    evidence_run,
    runner,
    say,
)

SCOPE = "e7a1c0de" + "a2" * 12
INSTANCE = "generated-boot"
TOKEN = "generated-computer-token"  # noqa: S105
ASK = case((say("ask"),), (), requires=("computer",))
FILE_ARGS = {"path": "scope.txt", "content": "generated eval scope"}
STAGING = "mkdir -p -- jobs/generated"


@pytest.fixture
async def guest(tmp_path, monkeypatch):
    vm = FakeSandboxRuntime()
    computerd = load_computerd()
    workspace = tmp_path / "workspace"

    async def run(_self, scope, payload, **_):
        assert payload["command"] == STAGING
        result = await vm.run(scope=scope, command=payload["command"],
                              timeout_s=payload["timeout_s"])
        return asdict(result)

    async def tmux(_self, scope):
        observed = await vm.state(scope=scope)
        return {"tmux": [asdict(row) for row in observed.tmux or ()]}

    def processes(_self, _scope, **_):
        return {"processes": []}

    monkeypatch.setattr(computerd.Computer, "run", run)
    monkeypatch.setattr(computerd.Computer, "tmux_sessions", tmux)
    monkeypatch.setattr(computerd.Computer, "processes", processes)
    calls = []

    @web.middleware
    async def observe(request, handler):
        if request.method == "POST":
            calls.append((request.path, (await request.json())["scope"]))
        return await handler(request)

    app = computerd.create_app(root=workspace, token=TOKEN, isolate_scopes=False,
                               bound_scope=SCOPE, boot_id=INSTANCE)
    app.middlewares.append(observe)
    async with TestServer(app) as server:
        registry = tmp_path / "scopes"
        registry.mkdir()
        (registry / f"{SCOPE}.json").write_text(json.dumps({
            "scope": SCOPE, "instance": INSTANCE, "endpoint": str(server.make_url("")),
        }))
        yield registry, workspace, calls, vm


def _runner(db, template, model, tmp_path, monkeypatch, registry, *, lifecycle=""):
    run = runner(db, template, model, tmp_path, overrides={
        "computer.enabled": True, "computer.scoped.enabled": True,
        "computer.scoped.registry": str(registry),
        "computer.scoped.lifecycle_socket": lifecycle,
        "subagent.enabled": True, "obs.metrics.port": 0,
        "media.encryption_key_env": "NORA_TEST_EVAL_MEDIA_KEY",
    })
    monkeypatch.setenv("NORA_COMPUTER_TOKEN", TOKEN)
    run.spec.workdir.mkdir()
    cfg = build_config(replace(run.spec, environment=IsolatedServices(
        database_url=db, applications={})))
    for cfg_model in (cfg.llm, *cfg.providers.values()):
        monkeypatch.setenv(cfg_model.api_key_env, "synthetic-model-credential")
    monkeypatch.setenv(cfg.media.encryption_key_env, base64.b64encode(bytes(range(32))).decode())
    run.computer_scope = SCOPE
    return run, cfg


@asynccontextmanager
async def _subject(db, tmp_path, monkeypatch, registry, *, lifecycle="") -> AsyncIterator[Subject]:
    model = GeneratedModel()
    run, cfg = _runner(db, "", model, tmp_path, monkeypatch, registry, lifecycle=lifecycle)
    bridge = BridgeStubs(ASK.world.transports, ASK.world.handles)
    apps, playback = _applications(ASK, cfg, bridge, model)
    computer = await EvalComputer.from_config(SCOPE, cfg)
    env = IsolatedServices(
        database_url=db, applications=apps, redis=True, computer=computer,
        url_world=playback.url_world, promote_denials=True)
    bridge.environment = env
    playback.bind(env)
    async with env:
        subject = await obtain(replace(run.spec, database_url=db, room=ROOM, environment=env))
        lifecycle = subject.deps.computer_lifecycle
        assert lifecycle is not None
        # Direct tool probes drive the queue and sweeper explicitly.
        for loop in lifecycle._loops:
            loop.cancel()
        await asyncio.gather(*lifecycle._loops, return_exceptions=True)
        yield subject
        env.check()
    assert not model.requests


async def _write(subject, kind):
    deps = subject.deps
    platform, room_id = ROOM
    room = Room(
        platform=platform, conversation_id=room_id, roster_source=None,
        persons=deps.persons, access=deps.access, tagger=MILES)
    specs = deps.engagement._tool_registry.specs(
        store=deps.audit, conversation_id=room_id, conversation_type=kind,
        persons=deps.persons, deliverer=None, metrics=deps.metrics, room=room)
    tool = next(tool for tool in specs if tool.name == "computer_write")
    return await tool.call(**FILE_ARGS)


def _assert_write(guest):
    _, workspace, calls, _ = guest
    assert [scope for path, scope in calls if path == "/v1/write"] == [SCOPE]
    assert (workspace / SCOPE / FILE_ARGS["path"]).read_text() == FILE_ARGS["content"]


async def test_group_call_uses_the_eval_scope(clean_pg_url, tmp_path, monkeypatch, guest):
    async with _subject(clean_pg_url, tmp_path, monkeypatch, guest[0]) as subject:
        reply = await _write(subject, "group")
        assert reply["status"] == "ok", reply
        _assert_write(guest)


async def test_dm_call_uses_the_eval_scope(clean_pg_url, tmp_path, monkeypatch, guest):
    async with _subject(clean_pg_url, tmp_path, monkeypatch, guest[0]) as subject:
        reply = await _write(subject, "direct")
        assert reply["status"] == "ok", reply
        _assert_write(guest)


async def test_deferred_readmission_keeps_the_eval_scope(
    clean_pg_url, tmp_path, monkeypatch, guest,
):
    async with _subject(clean_pg_url, tmp_path, monkeypatch, guest[0]) as subject:
        queued = subject.deps.computer_queue_runner
        assert queued is not None
        dispatch = queued._dispatch["native"]
        now = datetime.now(UTC)
        row = ComputerTask(
            id=uuid4(), scope=SCOPE, kind="native", status="queued",
            payload={"tool": "computer_write", "args": FILE_ARGS},
            origin={"platform": ROOM[0], "conversation_id": ROOM[1], "conversation_type": "group",
                    "actor": "tag", "requester_person_id": MILES.person_id},
            created_at=now, updated_at=now,
        )
        refused = await dispatch(replace(row, scope=computer_unit_scope(subject.unit)))
        assert refused.get("no_guest_effect") is True
        reply = await dispatch(row)
        assert reply["status"] == "ok", reply
        _assert_write(guest)


async def test_production_derived_scope_is_refused(tmp_path):
    model = GeneratedModel()
    run = runner("", "", model, tmp_path)
    run.computer_scope = computer_unit_scope("generated-unit")
    with evidence_run(tmp_path):
        trial = await run.run(ASK)
    assert (trial.verdict, trial.error) == (
        ERROR, "EvidenceError: case requires a reserved eval computer scope")
    assert not model.requests


async def test_missing_eval_scope_errors_before_driving(tmp_path):
    model = GeneratedModel()
    with evidence_run(tmp_path):
        trial = await runner("", "", model, tmp_path).run(ASK)
    assert (trial.verdict, trial.error) == (
        ERROR, "EvidenceError: case requires a reserved eval computer scope")
    assert not model.requests and not trial.projections


async def test_eval_call_bypasses_the_lifecycle_controller(
    clean_pg_url, tmp_path, monkeypatch, guest,
):
    calls = []

    async def control(reader, writer):
        calls.append(await reader.read())
        writer.close()

    address = Path("/tmp") / f"eval-control-{uuid4().hex}.sock"  # noqa: S108
    try:
        async with await asyncio.start_unix_server(control, path=address), _subject(
            clean_pg_url, tmp_path, monkeypatch, guest[0], lifecycle=str(address),
        ) as subject:
            assert subject.cfg.computer.scoped.lifecycle_socket == str(address)
            reply = await _write(subject, "group")
            assert reply["status"] == "ok", reply
            assert subject.deps.browser_manager is not None
            await subject.deps.browser_manager.sweep()
            _assert_write(guest)
        assert not calls
    finally:
        address.unlink(missing_ok=True)


async def test_subagent_staging_uses_the_eval_scope(clean_pg_url, tmp_path, monkeypatch, guest):
    async with _subject(clean_pg_url, tmp_path, monkeypatch, guest[0]) as subject:
        assert subject.deps.subagent_backend is not None
        staged = await subject.deps.subagent_backend._runner._stage(
            str(uuid4()),
            {"platform": ROOM[0], "conversation_id": ROOM[1], "conversation_type": "group",
             "requester_person_id": MILES.person_id},
            "jobs/generated", [],
        )
        assert staged
        assert guest[3].runs == [(SCOPE, STAGING)]
        assert ("/v1/run", SCOPE) in guest[2]


async def test_runner_drives_a_case_with_its_verified_computer(
    clean_pg_url, pg_template, tmp_path, monkeypatch, guest,
):
    model = GeneratedModel(first_tool=("computer_write", FILE_ARGS))
    run, _ = _runner(clean_pg_url, pg_template, model, tmp_path, monkeypatch, guest[0])
    monkeypatch.setenv("NORA_COMPUTER_STATE_DIR", str(tmp_path))
    ComputerManifest.create(SCOPE)
    asks_for_write = replace(ASK, expect=(check("ask", "tools", all=["computer_write"]),))
    with evidence_run(tmp_path):
        trial = await run.run(asks_for_write)
    assert trial.verdict == PASS, trial
    assert model.requests
    _assert_write(guest)
