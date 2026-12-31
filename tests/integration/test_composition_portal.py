"""The real composition with no bridged platform and no Redis (docs/design/web/chat.md: «The
portal needs no bridge»): the runner is composed alone, reports healthy, answers a portal turn
and shuts down. Generated placeholders."""

from __future__ import annotations

import time
import tomllib
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
import tomli_w
from aiohttp import web

from nora.__main__ import build_app
from nora.domain.lineage import PORTAL
from nora.infra.sql.schema import BRIDGE_WORK, MESSAGES
from tests.integration.portal_world import Echo, owe_on

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
MS = 1_760_000_000_000


@pytest.fixture
async def env(tmp_path, monkeypatch, aiohttp_server, clean_pg_url, example_config_path):
    """Signal on its own daemon (`mode = "direct"`), nothing bridged and no Redis URL, and one
    person allowed `direct` on the primary unit."""
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    daemon = web.Application()
    daemon.router.add_get("/api/v1/accounts", lambda _: web.json_response(["+85290000100"]))
    daemon.router.add_route("*", "/{tail:.*}", lambda _: web.json_response({"ok": True}))
    server = await aiohttp_server(daemon)
    cfg = tomllib.loads(example_config_path.read_text())
    cfg["platforms"]["signal"].update(mode="direct", base_url=str(server.make_url("")).rstrip("/"))
    cfg["store"]["data_dir"] = str(tmp_path)
    cfg["doctrine"]["dir"] = str(ROOT / "nora" / "doctrine")
    cfg["dreamer"]["dir"] = str(ROOT / "nora" / "prompts" / "reflection")
    cfg["identity_file"] = str(tmp_path / "identity.toml")
    cfg["policy_file"] = str(tmp_path / "policy.toml")
    cfg["obs"]["metrics"]["port"] = 0
    (tmp_path / "identity.toml").write_text(
        "[persons.miles]\nname = \"Miles\"\n[[persons.miles.signal]]\nphone = \"+852111\"\n")
    (tmp_path / "policy.toml").write_text(
        'default = "deny"\n[dm]\npersons = ["miles"]\n'
        '[[conversations]]\nplatform = "signal"\nid = "Z3JvdXA="\nlabel = "group"\n'
        'persons = "*"\nunit = "family"\n'
        '[units.family]\nprimary = true\n')
    path = tmp_path / "config.toml"
    path.write_text(tomli_w.dumps(cfg))
    return path


async def test_with_no_bridge_the_app_answers_a_portal_turn(env):
    app = await build_app(env)
    try:
        runtime = app.deps.bridge_runtime
        assert (runtime.accounts, runtime.inspector) == ({}, None)
        assert (await runtime.health())["ok"] is True
        assert runtime.runner._adapters[PORTAL].record_step == runtime.store.record_step
        fire = app.deps.proactive_poller._proactive._room  # what is due reaches a portal room too
        assert fire.adapters[PORTAL].platform == PORTAL and fire.portal_lines is not None
        assert fire.media_join is not None
        assert fire.adapters["signal"] is app.deps.registry.adapters["signal"]
        app.deps.engagement._runner = model = Echo()  # the model is the one thing scripted
        turn_id = await owe_on(app.deps.record_store, runtime.store, "Fixture question",
                               person="miles", at_ms=MS, operation=str(uuid.uuid4()),
                               unit="family")
        work = await runtime.runner._claim_next(frozenset({"turn"}))
        assert work is not None and work.id == turn_id
        await runtime.runner._execute(work)
        async with runtime.store._engine.connect() as conn:
            said = (await conn.execute(sa.select(MESSAGES.c.body).where(
                MESSAGES.c.platform == PORTAL, MESSAGES.c.is_nora == 1))).scalars().all()
            state = (await conn.execute(sa.select(BRIDGE_WORK.c.state).where(
                BRIDGE_WORK.c.id == turn_id))).scalar_one()
    finally:
        await app.shutdown()
    assert model.invocations == 1
    assert said == ["reply-to-Fixture question"] and state == "done"


async def test_a_turn_of_the_composed_app_tells_whether_its_model_answers(env, aiohttp_server):
    gateway = web.Application()
    gateway.router.add_route("*", "/{tail:.*}", lambda _: web.json_response({}, status=503))
    address = str((await aiohttp_server(gateway)).make_url("/v1"))
    cfg = tomllib.loads(env.read_text())
    cfg["llm"]["base_url"] = address
    env.write_text(tomli_w.dumps(cfg))
    app = await build_app(env)
    try:
        answers, runtime = app.deps.model_answers, app.deps.bridge_runtime
        answers.answered()
        await owe_on(app.deps.record_store, runtime.store, "Fixture question", person="miles",
                     at_ms=MS, operation=str(uuid.uuid4()), unit="family")
        await runtime.runner._execute(await runtime.runner._claim_next(frozenset({"turn"})))
        answers.clock = lambda: time.time() + 600  # nobody asked again for ten minutes
        state, _since = answers.known()
    finally:
        await app.shutdown()
    assert state == "down"
