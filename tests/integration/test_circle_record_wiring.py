"""The composed agent records the managed circles it reads; a process on a past clock, or
one booted without a config, records none, and the latter does not go by rooms it never saw.

Built by the real `identity_backend` over Postgres. One local HTTP server stands in for
the Ory listeners' boot probes and the collector's `/memberships`."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from aiohttp import web
from aiohttp.test_utils import TestServer

from nora.app.composition_stores import identity_backend
from nora.config_identity import IdentityBackendConfig, ManagedOryConfig
from nora.obs.metrics import Metrics
from nora.policy import load_policy
from tests.builders import override_config

pytestmark = pytest.mark.asyncio

CIRCLE = "generated-wiring-circle"
POLICY = (
    '[[conversations]]\nplatform = "signal"\nid = "generated-wiring-room"\n'
    'label = "Generated Wiring Room"\npersons = "*"\n\n'
    '[[conversations]]\nplatform = "discord"\nguild = "100000000000000123"\n'
    'label = "Generated Wiring Server"\npersons = "*"\n'
)


def _boundary() -> web.Application:
    async def absent(request: web.Request) -> web.Response:
        return web.json_response({}, status=404)

    async def denied(request: web.Request) -> web.Response:
        asked = (await request.json())["tuples"]
        return web.json_response({"results": [{"allowed": False} for _ in asked]})

    async def no_entries(request: web.Request) -> web.Response:
        return web.json_response({"relation_tuples": []})

    async def memberships(request: web.Request) -> web.Response:
        return web.json_response({"circles": [{
            "circle_id": CIRCLE, "observed_ms": int(time.time() * 1000),
            "member_ids": ["generated-wiring-member"]}]})

    app = web.Application()
    app.router.add_get("/admin/identities/by/external/{id}", absent)
    app.router.add_post("/relation-tuples/batch/check", denied)
    app.router.add_get("/relation-tuples", no_entries)
    app.router.add_get("/memberships", memberships)
    return app


@pytest.mark.parametrize(
    ("record", "semantic_clock", "recorded"),
    [
        (True, None, [{CIRCLE: []}]),
        (True, lambda: datetime(2026, 12, 1, tzinfo=UTC), []),
        (False, None, []),
    ],
    ids=["live", "past clock", "no boot config"],
)
async def test_the_composed_agent_records_the_circles_it_reads(
    example_config: Any, clean_pg_url: str, tmp_path: Path,
    record: bool, semantic_clock: Any, recorded: list[Any],
) -> None:
    path = tmp_path / "policy.toml"
    path.write_text(POLICY)
    async with TestServer(_boundary()) as server:
        url = str(server.make_url("")).rstrip("/")
        cfg = override_config(example_config, {
            "identity": IdentityBackendConfig(backend="managed", managed=ManagedOryConfig(
                kratos_admin_url=url, kratos_public_url=url,
                keto_read_url=url, keto_write_url=url)),
            "presence.enabled": True, "presence.refresh_url": url,
            "presence.managed_circle_ids": (CIRCLE,),
        })
        cfg._credentials = {cfg.store.database_url_env: clean_pg_url,
                            cfg.presence.directory_key_env: "generated-directory-key"}
        wired = await identity_backend(
            load_policy(path), cfg, Metrics(), None,
            record=record, semantic_clock=semantic_clock)
        engine = wired.database.engine
        try:
            assert await wired.access.life360_memberships() == ()  # read, nobody bound
            # Nobody listed the server's channels here: only Nora's own record would do.
            assert await wired.managed.services.topology.rooms_known() is record
            async with engine.connect() as conn:
                rows = await conn.execute(sa.text(
                    "SELECT b.content FROM config_revision r JOIN revision_blob b "
                    "ON b.sha256 = r.content_sha256 WHERE r.file = 'circles'"))
                assert [json.loads(row[0]) for row in rows] == recorded
        finally:
            await wired.managed.session.close()
            await engine.dispose()
