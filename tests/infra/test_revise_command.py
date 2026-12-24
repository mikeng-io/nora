"""`nora memory revise-claims` as an operator types it, on a database from before it."""

from __future__ import annotations

import asyncio
import json
import sys
import tomllib
from pathlib import Path

import tomli_w
from aiohttp import web
from alembic import command

from nora.infra.sql.migrations_runner import alembic_config, head_revision
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.test_main import ROOT
from tests.test_main import env as env


async def _nora(config: Path, *arguments: str) -> tuple[int, str]:
    """The command as an operator types it, in a process of its own."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "nora", "--config", str(config), *arguments, cwd=ROOT,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    said, _ = await asyncio.wait_for(process.communicate(), 60)
    return process.returncode, said.decode()


async def test_the_reviser_is_run_by_hand_on_a_database_from_before_it(
    env, clean_pg_url, scenario, aiohttp_server,
):
    asked = []

    async def complete(request):
        asked.append(await request.json())
        notes = asked[-1]["messages"][-1]["content"].count("<note ")
        said = {"claims": [{"n": n, "title": "Release 8.0.3", "summary": "It waits."}
                           for n in range(1, notes + 1)]}
        return web.json_response({
            "id": "x", "object": "chat.completion", "created": 0, "model": "generated",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": json.dumps(said)}}],
            "usage": {"prompt_tokens": 500, "completion_tokens": 40, "total_tokens": 540}})

    app = web.Application()
    app.router.add_post("/{tail:.*}", complete)
    model = await aiohttp_server(app)
    cfg = tomllib.loads(env.read_text())
    cfg["llm"]["base_url"] = str(model.make_url("/v1"))
    env.write_text(tomli_w.dumps(cfg))
    for n in range(23):
        await scenario.claim(f"claim-{n}", part="situation", content={"text": "It waits."})
    await scenario.engine.dispose()
    await asyncio.to_thread(
        command.downgrade, alembic_config(clean_pg_url), "0213_channel_category")

    assert await _nora(env, "migrate") == (0, f"schema at {head_revision()}\n")
    status, said = await _nora(env, "memory", "revise-claims")
    assert status == 0 and "lack a part: 23" in said and asked == [], said
    write = ("memory", "revise-claims", "--apply", "--parallel", "4", "--per-minute", "6000")
    status, said = await _nora(env, *write, "--limit", "10")
    assert status == 0 and "10 claim(s) got a part" in said, said
    status, said = await _nora(env, *write)
    assert status == 0 and "13 claim(s) got a part" in said, said
    assert "1000 tokens in and 80 out" in said and "It waits" not in said
    status, said = await _nora(env, *write)
    assert status == 0 and "lack a part: 0" in said and len(asked) == 3
