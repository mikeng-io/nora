"""`nora memory revise-claims` as an operator types it, on a database from before it."""

from __future__ import annotations

import asyncio
import json
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
import tomli_w
from aiohttp import web
from alembic import command

from nora.infra.sql.cognitive_graph_schema import CLAIM, INTENTION
from nora.infra.sql.migrations_runner import alembic_config, head_revision
from tests.builders import HONG_KONG
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention
from tests.test_main import ROOT
from tests.test_main import env as env


async def _nora(config: Path, *arguments: str) -> tuple[int, str]:
    """The command as an operator types it, in a process of its own."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "nora", "--config", str(config), *arguments, cwd=ROOT,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    said, _ = await asyncio.wait_for(process.communicate(), 60)
    return process.returncode, said.decode()


async def _model(env, aiohttp_server, answer) -> list[dict]:
    """What the configured model was asked; it answers with what `answer` makes of a prompt."""
    asked = []

    async def complete(request):
        asked.append(await request.json())
        said = answer(asked[-1]["messages"][-1]["content"])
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
    return asked


@pytest.mark.before_the_drop
async def test_the_reviser_is_run_by_hand_on_a_database_from_before_it(
    env, clean_pg_url, scenario, aiohttp_server,
):
    asked = await _model(env, aiohttp_server, lambda prompt: {"claims": [
        {"n": n, "title": "Release 8.0.3", "summary": "仲未出。", "sort": "ongoing"}
        for n in range(1, prompt.count("<note ") + 1)]})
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
    assert all('language="yue-Hant-HK"' in one["messages"][-1]["content"] for one in asked)
    status, said = await _nora(env, *write)
    assert status == 0 and "lack a part: 0" in said and len(asked) == 3


async def test_what_was_written_down_twice_is_found_and_put_down_for_a_look(
    env, scenario, aiohttp_server, tmp_path,
):
    asked = await _model(env, aiohttp_server, lambda _: {"groups": [{"main": 1, "parts": [2]}]})
    for n, title in enumerate(("Dinner on the 27th", "Names for the 27th")):
        await scenario.claim(f"claim-{n}", part="situation", sort="plan", title=title,
                             valid_to=datetime.now(UTC) + timedelta(days=n + 1))
    await scenario.claim("reels", part="situation", sort="noticed", title="Forwarded reels")
    plan = tmp_path / "joins.json"
    status, said = await _nora(env, "memory", "join-matters", "--find", str(plan))
    assert status == 0 and "stand alone: 2" in said and "hang 1 under 1" in said, said
    assert "Dinner" not in said and "reels" not in asked[0]["messages"][-1]["content"]
    examples = tmp_path / "joins.examples.txt"
    assert examples.read_text() == "Dinner on the 27th\n  - Names for the 27th\n"
    assert (plan.stat().st_mode | examples.stat().st_mode) & 0o077 == 0


async def test_the_day_a_plan_names_is_found_and_put_down_for_a_look(
    env, scenario, aiohttp_server, tmp_path,
):
    ahead = datetime.now(HONG_KONG) + timedelta(days=3)
    words = f"{ahead.day} {ahead:%B}"
    asked = await _model(env, aiohttp_server, lambda _: {"notes": [
        {"n": 1, "first_day": f"{ahead:%Y-%m-%d}", "last_day": f"{ahead:%Y-%m-%d}",
         "words": words, "part_of_day": "evening"}]})
    now = datetime.now(UTC)
    await scenario.claim("dinner", part="situation", sort="plan", asserted_at=now,
                         content={"text": f"Dinner on {words}, no place yet."})
    await scenario.claim("hike", part="situation", sort="plan", asserted_at=now,
                         content={"text": "A hike some day."})
    plan = tmp_path / "days.json"
    status, said = await _nora(env, "memory", "date-plans", "--find", str(plan))
    assert status == 0 and "do not say their day: 2" in said and "given it: 1" in said, said
    assert "1 not answered" in said and "Dinner" not in said and len(asked) == 1
    [day] = json.loads(plan.read_text())["days"]
    assert (day["id"], day["part_of_day"], day["had_end"]) == ("dinner", "evening", None)
    assert day["valid_from"].startswith(f"{ahead:%Y-%m-%d}T00:00")
    examples = tmp_path / "days.examples.txt"
    assert "no place yet" in examples.read_text() and "A hike" not in examples.read_text()
    assert (plan.stat().st_mode | examples.stat().st_mode) & 0o077 == 0


async def test_copied_headers_are_found_taken_off_and_put_back_without_a_model(
    env, scenario, tmp_path,
):
    header = "Do not share. Room room:ee9f4778814f. "
    await scenario.claim("copied", part="situation", title="Do not share. Dinner",
                         content={"text": header + "No place yet."})
    await scenario.claim("own", part="fact", content={"text": "Do not share the address."})
    await scenario.claim("later", part="fact", content={"text": header + "Said again since."})
    await intention(scenario, "step", content=header + "Book a table")

    async def held() -> dict[str, object]:
        async with scenario.engine.connect() as conn:
            claims = (await conn.execute(sa.select(CLAIM.c.id, CLAIM.c.content))).all()
            steps = (await conn.execute(sa.select(INTENTION.c.id, INTENTION.c.content))).all()
        return {row.id: row.content for row in (*claims, *steps)}

    before, plan = await held(), tmp_path / "notes.json"
    status, said = await _nora(env, "memory", "clean-notes", "--find", str(plan))
    assert status == 0 and "2 claim(s)" in said and "1 intention(s)" in said, said
    assert "place" not in said and await held() == before
    assert plan.stat().st_mode & 0o077 == 0
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == "later").values(
            content={"text": "Something else."}))
    status, said = await _nora(env, "memory", "clean-notes", "--apply", str(plan))
    assert status == 0 and "2 written" in said and "1 changed since" in said, said
    after = await held()
    assert after["copied"] == {"text": "No place yet."} and after["step"] == "Book a table"
    assert after["own"] == before["own"] and after["later"] == {"text": "Something else."}
    status, said = await _nora(env, "memory", "clean-notes", "--undo", str(plan))
    assert status == 0 and "2 written" in said, said
    assert await held() == {**before, "later": {"text": "Something else."}}
