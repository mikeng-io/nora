"""Integration tests: the public door's own process over real Postgres and the pinned Ory stack:
readiness, a dependency that fails, a schema behind its head, a policy reload, its share of the
database, and what it logs."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from sqlalchemy.engine import make_url

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.migrations_runner import alembic_config, head_revision
from tests.integration.managed_ory import _docker
from tests.integration.public_door_world import (
    POLICY,
    door_config,
    door_world,
    ory,
    started,
)

pytestmark = pytest.mark.integration

__all__ = ["ory"]


@contextmanager
def paused(container: str) -> Iterator[None]:
    """`container` stops answering, keeping its ports, until the block ends."""
    _docker("pause", container)
    try:
        yield
    finally:
        _docker("unpause", container)


async def _ready_answer(process: Any) -> tuple[int, Any]:
    async with aiohttp.ClientSession() as http, http.get(
            f"http://127.0.0.1:{process.port}/ready") as resp:
        return resp.status, await resp.json()


async def test_a_database_down_at_start_leaves_the_door_listening_and_not_ready(
    example_config: Any, tmp_path: Path, ory: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://door:generated@127.0.0.1:9/none")
    async with started(door_config(example_config, tmp_path, ory)) as process:
        assert await _ready_answer(process) == (503, {"ready": False})
        async with aiohttp.ClientSession() as http, http.get(
                f"http://127.0.0.1:{process.port}/v1/files/documents",
                headers={"Authorization": "Bearer generated"}) as resp:
            assert resp.status == 503


@pytest.mark.parametrize("which", [0, 1], ids=["keto", "kratos"])
async def test_ory_down_at_start_is_not_ready_until_it_answers(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str, which: int,
) -> None:
    cfg = door_config(example_config, tmp_path, ory)
    with paused(ory.containers[which]):
        async with started(cfg) as process:
            assert await _ready_answer(process) == (503, {"ready": False})
    async with started(cfg) as process:
        assert await _ready_answer(process) == (200, {"ready": True})


async def test_a_dependency_down_later_is_unavailable_and_served_again_when_it_returns(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory)
    async with door_world(cfg, clean_pg_url) as world:
        assert (await world.get("/v1/files/documents", headers=world.headers))[0] == 200
        for container in ory.containers:
            with paused(container):
                assert not await world.process.readiness.check()
                status, _ = await world.get("/v1/files/documents", headers=world.headers)
                assert status == 503
                assert (await world.get("/ready"))[0] == 503
            assert await world.process.readiness.check()
            status, body = await world.get("/v1/files/documents", headers=world.headers)
            assert (status, [d["title"] for d in body["payload"]["items"]]) == (200, ["Plans"])


@pytest.mark.fresh_database
async def test_a_schema_behind_the_head_it_was_built_for_is_not_ready(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    head = head_revision()
    behind = ScriptDirectory.from_config(alembic_config(clean_pg_url)).get_revision(head)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with started(door_config(example_config, tmp_path, ory)) as process:
            assert await process.readiness.check()
            async with engine.begin() as conn:
                await conn.execute(sa.text("UPDATE alembic_version SET version_num = :v"),
                                   {"v": behind.down_revision})
            assert not await process.readiness.check()
            assert await _ready_answer(process) == (503, {"ready": False})
    finally:
        await engine.dispose()


async def test_a_policy_change_is_seen_without_a_restart(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory)
    async with door_world(cfg, clean_pg_url) as world:
        status, rooms = await world.get("/v1/management/rooms", headers=world.headers)
        assert (status, [r["name"] for r in rooms["payload"]["items"]]) == (200, ["Family"])

        cfg.policy_file.write_text(POLICY.replace('"Family"', '"Family Home"'), encoding="utf-8")
        await world.process.reload.apoll()

        status, rooms = await world.get("/v1/management/rooms", headers=world.headers)
        assert (status, [r["name"] for r in rooms["payload"]["items"]]) == (200, ["Family Home"])


async def test_a_statement_over_the_limit_ends_unavailable(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory, statement_timeout_seconds=0.5)
    async with door_world(cfg, clean_pg_url) as world:
        engine = create_sql_engine(clean_pg_url)
        try:
            async with engine.begin() as conn:
                # A writer holds the table; the door's read may not wait past its limit.
                await conn.execute(sa.text("LOCK TABLE documents IN ACCESS EXCLUSIVE MODE"))
                started_at = time.monotonic()
                status, body = await world.get("/v1/files/documents", headers=world.headers,
                                               timeout=aiohttp.ClientTimeout(total=10))
                waited = time.monotonic() - started_at
        finally:
            await engine.dispose()
    assert (status, body["outcome"]) == (503, "unavailable")
    assert waited < 3.0


async def test_fifty_requests_at_once_never_grow_the_pool_past_its_size(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory, pool_size=2,
                      statement_timeout_seconds=5.0)
    async with door_world(cfg, clean_pg_url) as world:
        answers = await asyncio.gather(*(
            world.get("/v1/files/documents", headers=world.headers) for _ in range(50)))
        engine = create_sql_engine(clean_pg_url)
        try:
            async with engine.connect() as conn:
                opened = (await conn.execute(sa.text(
                    "SELECT count(*) FROM pg_stat_activity WHERE application_name = "
                    "'nora_public_door' AND datname = current_database()"))).scalar()
        finally:
            await engine.dispose()
    assert {status for status, _ in answers} == {200}
    assert all([d["title"] for d in body["payload"]["items"]] == ["Plans"] for _, body in answers)
    assert 1 <= opened <= 2


async def test_no_log_line_names_a_key_a_credentialed_url_a_person_or_a_session(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    cfg = door_config(example_config, tmp_path, ory)
    async with door_world(cfg, clean_pg_url) as world:
        with paused(ory.containers[0]):
            assert not await world.process.readiness.check()
            await world.get("/v1/files/documents", headers=world.headers)
        assert await world.process.readiness.check()
        secrets = (world.token, world.person, clean_pg_url,
                   make_url(clean_pg_url).password or "unset")
    logged = "\n".join(record.getMessage() for record in caplog.records)

    assert "public door not ready: keto unavailable" in logged
    assert "public door stopped" in logged
    assert [s for s in secrets if s in logged] == []
