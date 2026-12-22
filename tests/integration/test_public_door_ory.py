"""Integration tests: the public door as one function builds it, over real Postgres at head and
the pinned Ory stack, serving a person with a real Kratos session."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import sqlalchemy as sa

from nora.app.public_door import SharedParts, open_door_parts, public_door
from nora.documents.app.media import encode_blob_key
from nora.infra.sql.engine import create_sql_engine
from nora.obs.health import serve
from nora.policy import load_policy
from tests.integration.public_door_world import (
    PORTAL_ORIGIN,
    UNIT,
    door_config,
    door_world,
    ory,
    started,
)

pytestmark = pytest.mark.integration

__all__ = ["ory"]

CONTRACT = Path(__file__).resolve().parents[2] / "portal" / "contract" / "v1.json"


async def test_the_composed_door_serves_a_person_their_reads_and_an_operation(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory)
    async with door_world(cfg, clean_pg_url) as world:
        status, sessions = await world.get("/v1/management/sessions", headers=world.headers)
        assert (status, sessions["outcome"], len(sessions["payload"]["items"])) == (200, "ok", 1)

        status, documents = await world.get("/v1/files/documents", headers=world.headers)
        assert (status, [d["title"] for d in documents["payload"]["items"]]) == (200, ["Plans"])

        status, threads = await world.get(f"/v1/graph/threads?unit={UNIT}",
                                          headers=world.headers)
        assert (status, [t["text"] for t in threads["payload"]["items"]]) == (
            200, ["Book the hall"])

        status, messages = await world.get("/v1/graph/messages?room=accounts",
                                           headers=world.headers)
        assert (status, [m["text"] for m in messages["payload"]["items"]]) == (
            200, ["hello back", "hello nora"])

        # The test stack runs no presence collector, so whose position may be shown is unknown.
        status, positions = await world.get("/v1/presence/positions", headers=world.headers)
        assert (status, positions["outcome"]) == (503, "unavailable")

        operation = {"id": str(uuid.uuid4()), "kind": "archive",
                     "subject": str(world.document), "observed_revision": 1}
        async with world.http.post(f"{world.base}/v1/files/operations", json=operation,
                                   headers=world.headers) as resp:
            assert (resp.status, (await resp.json())["outcome"]) == (200, "complete")


async def test_only_a_person_is_a_caller_and_the_sign_in_steps_say_unavailable(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    operator, service = "generated-operator-token-81", "generated-bridge-token-81"
    monkeypatch.setenv("NORA_OPERATOR_TOKEN", operator)
    monkeypatch.setenv("NORA_BRIDGE_API_TOKEN", service)
    cfg = door_config(example_config, tmp_path, ory)
    async with door_world(cfg, clean_pg_url) as world:
        for token in (operator, service):
            status, _ = await world.get("/v1/files/documents",
                                        headers={"Authorization": f"Bearer {token}"})
            assert status == 401, token
        assert (await world.get("/v1/files/documents"))[0] == 401
        assert (await world.get("/v1/contract"))[0] == 401

        # No code can be sent from here: the step answers unavailable, never "sent".
        async with world.http.post(
            f"{world.base}/v1/sign-in/code", json={"platform": "signal", "account": "+85200000000"},
            headers={"Origin": PORTAL_ORIGIN},
        ) as resp:
            assert resp.status == 503
        async with world.http.post(
            f"{world.base}/v1/sign-in/session", json={"challenge_id": "x", "code": "123456"},
            headers={"Origin": PORTAL_ORIGIN},
        ) as resp:
            assert resp.status == 503


async def test_the_contract_the_door_serves_is_the_portals_copy(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory)
    async with door_world(cfg, clean_pg_url) as world:
        status, served = await world.get("/v1/contract", headers=world.headers)

    assert status == 200
    assert served == json.loads(CONTRACT.read_text())


async def test_parts_handed_in_outlive_the_door_and_parts_it_built_are_closed(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory)
    async with started(cfg) as own:
        built = own.parts.shared
    assert built.session.closed

    policy = load_policy(cfg.policy_file)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with aiohttp.ClientSession() as session:
            from nora.people import managed_services

            managed = managed_services(managed=cfg.identity.managed, session=session,
                                       policy=policy, engine=engine, credentials={})
            shared = SharedParts(managed=managed, doctrine=built.doctrine, blobs=None,
                                 metrics=built.metrics, session=session)
            parts = await open_door_parts(cfg, engine, policy=policy,
                                          database_url=clean_pg_url, shared=shared)
            runner = await serve(public_door(parts), 0, host="127.0.0.1")
            await runner.cleanup()
            await parts.aclose()

            assert not session.closed
            async with engine.connect() as conn:
                assert (await conn.execute(sa.text("SELECT 1"))).scalar() == 1
            assert await managed.grants_reachable()
    finally:
        await engine.dispose()


@pytest.mark.parametrize("media", [
    {"media.enabled": True},
    {"media.rustfs.enabled": True, "media.rustfs.endpoint": "http://127.0.0.1:9"},
], ids=["no media key", "rustfs without its keys"])
async def test_files_bytes_without_their_key_are_unavailable_and_no_folder_is_made(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    monkeypatch: pytest.MonkeyPatch, media: dict[str, Any],
) -> None:
    from tests.builders import override_config

    if "media.rustfs.enabled" in media:
        monkeypatch.setenv("MEDIA_ENCRYPTION_KEY", "A" * 43 + "=")
    else:
        monkeypatch.delenv("MEDIA_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("RUSTFS_ROOT_USER", raising=False)
    monkeypatch.delenv("RUSTFS_ROOT_PASSWORD", raising=False)
    cfg = door_config(example_config, tmp_path, ory)
    cfg = override_config(cfg, {"media.rustfs": cfg.media.rustfs.model_copy(update={
        k.rsplit(".", 1)[1]: v for k, v in media.items() if k.startswith("media.rustfs.")})})
    async with door_world(cfg, clean_pg_url) as world:
        key = encode_blob_key(world.document, "a" * 64)
        status, body = await world.get(f"/v1/files/blobs/{key}", headers=world.headers)

    assert (status, body["outcome"]) == (503, "unavailable")
    assert not (tmp_path / "data" / "media").exists()
