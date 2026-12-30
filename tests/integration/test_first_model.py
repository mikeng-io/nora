"""Integration: Nora's own process, started without a model, takes the first one up at once, by
herself and as the same process."""


from __future__ import annotations

import asyncio
import os
import signal
import sys
import tomllib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import sqlalchemy as sa
import tomli_w

from nora.__main__ import build_app
from nora.app.settings import Change, change_settings
from nora.config.settings import SETTINGS
from nora.infra.credentials import make_master_key
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import DEPLOY_REVISION
from tests.test_main import env as env

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
_LONGEST = 60.0


def _new(path: Path, **more: Any) -> None:
    """The file of a new installation: her settings in the database, and none there yet."""
    data = tomllib.loads(path.read_text("utf-8"))
    for setting in SETTINGS.values():
        table: Any = data
        for part in setting.path[:-1]:
            table = table.get(part) if isinstance(table, dict) else None
        if isinstance(table, dict):
            table.pop(setting.path[-1], None)
    data["settings"] = {"source": "database"}
    data["llm"].pop("base_url", None)
    data["providers"] = {"maker": {
        "base_url": "http://maker.invalid/v1", "api_key_env": "GENERATED_KEY"}}
    data["platforms"]["signal"]["enabled"] = False
    for name, value in more.items():
        data.setdefault(name, {}).update(value)
    path.write_text(tomli_w.dumps(data), "utf-8")


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    made = create_sql_engine(clean_pg_url)
    yield made
    await made.dispose()


async def _starts(engine: Any) -> list[str]:
    """The model of each start on record, the first one first."""
    async with engine.connect() as conn:
        return list(await conn.scalars(sa.select(
            DEPLOY_REVISION.c.settings["llm.model"].astext).order_by(DEPLOY_REVISION.c.id)))


async def _until(process: Any, holds: Any) -> None:
    async with asyncio.timeout(_LONGEST):
        while not await holds():
            assert process.returncode is None, (await process.stdout.read()).decode()[-3000:]
            await asyncio.sleep(0.1)


async def test_the_first_model_is_taken_up_by_the_same_process(
    env, engine, monkeypatch, unused_tcp_port,
):
    _new(env)
    data = tomllib.loads(env.read_text("utf-8"))
    data["obs"]["metrics"]["port"] = unused_tcp_port
    env.write_text(tomli_w.dumps(data), "utf-8")
    monkeypatch.setenv("GENERATED_KEY", "generated")
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "nora", "--config", str(env), cwd=ROOT, env={**os.environ},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)

    async def _well() -> bool:
        try:
            async with aiohttp.ClientSession() as http, http.get(
                    f"http://127.0.0.1:{unused_tcp_port}/health") as said:
                return said.status == 200
        except aiohttp.ClientError:
            return False

    async def _started(*models: str) -> bool:
        return await _starts(engine) == list(models)

    try:
        await _until(process, _well)
        await _until(process, lambda: _started(""))
        for name, value in (("llm.provider", "maker"), ("llm.model", "talker")):
            await change_settings(engine, env, [Change(name, value, None)],
                                  operation_id=f"first-{name}", actor="first")
        await _until(process, lambda: _started("", "talker"))
        await _until(process, _well)
        # A stop is a stop, and what is changed from now on waits for the next start.
        await change_settings(engine, env, [Change("llm.model", "another", "talker")],
                              operation_id="later", actor="first")
        await asyncio.sleep(2.5)
        assert await _starts(engine) == ["", "talker"]
        process.send_signal(signal.SIGTERM)
        async with asyncio.timeout(_LONGEST):
            said, _ = await process.communicate()
        assert process.returncode == 0, said.decode()[-3000:]
        assert said.decode().count("starting again") == 1
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def test_she_is_composed_without_a_model_whatever_else_is_on(env, engine, monkeypatch):
    """Every job that asks a model in this process stands over what reaches nobody."""
    monkeypatch.setenv("GIPHY_API_KEY", "generated")
    monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", "0" * 64)
    _new(env, reaction={"enabled": True}, subagent={"enabled": True},
         compute={"enabled": True}, lessons={"enabled": True},
         judge={"model": "judging"})
    app = await build_app(env)
    try:
        assert app.cfg.llm.model == "" and app.live.changes
        assert app.deps.model_answers.known() == ("no_model", None), "Status is told so at once"
        assert str(app.deps.client.base_url) == "http://no-model.invalid"
    finally:
        await app.shutdown()


@pytest.mark.parametrize(("at_host", "known"), [
    (False, ("down", None)), (True, ("not_asked", None))], ids=["no_key", "key_at_the_host"])
async def test_a_chosen_model_without_a_key_is_told_at_the_start(
    env, engine, monkeypatch, tmp_path, at_host, known,
):
    monkeypatch.delenv("GENERATED_KEY", raising=False)
    if at_host:
        monkeypatch.setenv("GENERATED_KEY", "generated")
    public = make_master_key(tmp_path / "master")
    _new(env, llm={"provider": "maker", "model": "talker"}, settings={"source": "file"},
         custody={"instance": "nora", "public_key": public.text,
                  "master_key_file": str(tmp_path / "master")})
    app = await build_app(env)
    try:
        assert app.deps.model_answers.known() == known
    finally:
        await app.shutdown()
