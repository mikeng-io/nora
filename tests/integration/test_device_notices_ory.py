"""Device notices as the running parts are built, over real Postgres and the pinned Ory stack: the
door that stores who looks and forgets an ended session, and a whole Nora that rings."""

from __future__ import annotations

import asyncio
import contextlib
import tomllib
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
import tomli_w

from nora.__main__ import build_app
from nora.config.api import NotificationsConfig
from nora.conversation import SqlNotifiedDevices, WebPush
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.lineage import PORTAL
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.infra.push_keys import new_key_pair
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema_notified_devices import NOTIFIED_DEVICE, PORTAL_OPEN
from nora.people import KratosSessionAuthority
from tests.builders import override_config
from tests.infra.test_direct_transcript import say
from tests.integration.public_door_world import (
    POLICY,
    PORTAL_ORIGIN,
    _person,
    door_config,
    door_world,
    ory,
)
from tests.test_main import env as env

pytestmark = pytest.mark.integration

__all__ = ["ory"]

ADDRESS = "https://push.example/send/fixture"
KEY_NAME = "FIXTURE_NOTIFICATIONS_KEY"


async def _add(engine: Any, person: str, session: str, address: str, key: str) -> None:
    done = await SqlNotifiedDevices(engine).add(
        actor=person, operation_id=uuid.uuid4(), digest="0" * 64, session_id=session,
        address=address, label="fixture", public_key=key)
    assert done.outcome == "complete"


async def _eventually(read: Any, wanted: Any) -> Any:
    """What `read` answers once it is `wanted`, or after twenty seconds."""
    found = await read()
    for _ in range(200):
        if found == wanted:
            break
        await asyncio.sleep(0.1)
        found = await read()
    return found


@pytest.mark.parametrize("on", [True, False])
async def test_the_door_as_built_stores_who_looks_only_while_on_and_forgets_an_ended_session(
    example_config: Any, tmp_path: Any, ory: Any, clean_pg_url: str, on: bool,
) -> None:
    public, _ = new_key_pair()
    cfg = override_config(door_config(example_config, tmp_path, ory), {
        "api.notifications": NotificationsConfig(
            enabled=on, public_key=public, private_key_env=KEY_NAME)})
    engine = create_sql_engine(clean_pg_url)

    async def _looking() -> list[str]:
        async with engine.connect() as conn:
            return list(await conn.scalars(sa.select(PORTAL_OPEN.c.person_id)))

    async def _addresses() -> list[str]:
        async with engine.connect() as conn:
            return list(await conn.scalars(sa.select(NOTIFIED_DEVICE.c.address)))

    try:
        async with door_world(cfg, clean_pg_url) as world:
            cookie = {"Cookie": f"{SESSION_COOKIE_NAME}={world.token}", "Origin": PORTAL_ORIGIN}
            async with world.http.get(f"{world.base}/v1/changes", headers=cookie) as held:
                assert held.status == 200
                await held.content.readuntil(b"\n\n")  # the stream runs
                if on:
                    assert await _eventually(_looking, [world.person]) == [world.person]
                else:
                    await asyncio.sleep(1.0)
                    assert await _looking() == []

            _, read = await world.get("/v1/management/sessions", headers=world.headers)
            session = read["payload"]["items"][0]["id"]
            await _add(engine, world.person, session, ADDRESS, public)
            operation = {"id": str(uuid.uuid4()), "kind": "end_session", "subject": session}
            async with world.http.post(f"{world.base}/v1/management/operations", json=operation,
                                       headers=world.headers) as answer:
                assert answer.status in (200, 503), await answer.text()
            assert await _addresses() == []
    finally:
        await engine.dispose()


async def test_a_whole_nora_rings_for_her_line_and_forgets_whose_sessions_she_ends(
    env: Any, ory: Any, clean_pg_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    public, private = new_key_pair()
    values = tomllib.loads(env.read_text())
    values["identity"] = {"backend": "managed", "managed": {
        "kratos_admin_url": ory.kratos_admin, "kratos_public_url": ory.kratos_public,
        "keto_read_url": ory.keto_read, "keto_write_url": ory.keto_write}}
    values["api"] = {"public": {"portal_origin": PORTAL_ORIGIN}, "notifications": {
        "enabled": True, "public_key": public, "private_key_env": KEY_NAME}}
    env.write_text(tomli_w.dumps(values))
    (env.parent / "policy.toml").write_text(POLICY)
    monkeypatch.setenv(KEY_NAME, private)
    rung: list[str] = []

    async def _ring(_self: Any, address: str) -> str:
        rung.append(address)
        return "told"

    monkeypatch.setattr(WebPush, "ring", _ring)
    engine = create_sql_engine(clean_pg_url)

    async def _people() -> list[str]:
        async with engine.connect() as conn:
            return list(await conn.scalars(sa.select(NOTIFIED_DEVICE.c.person_id)))

    async def _rung() -> list[str]:
        return list(rung)

    # Stored before she starts, for a session nobody has: only her sweep can find it.
    await _add(engine, "fixture-gone", "s-gone", ADDRESS + "-gone", public)
    app = await build_app(env)
    run = asyncio.create_task(app.run())
    try:
        assert await _eventually(_people, []) == []
        http, person = app.deps.managed_session, f"nora-{uuid.uuid4().hex[:8]}"
        process: Any = SimpleNamespace(parts=SimpleNamespace(
            shared=SimpleNamespace(managed=app.deps.managed_services, ory=http)))
        cfg: Any = SimpleNamespace(identity=app.cfg.identity)
        await _person(process, cfg, person, str(uuid.uuid4()))
        published = await app.deps.managed_services.authority.publish()
        assert published.status.value == "complete", published
        sessions = KratosSessionAuthority(
            public=KratosPublicClient(http, ory.kratos_public),
            admin=KratosClient(http, ory.kratos_admin))
        _, held = await sessions.list_sessions(external_id=person)
        assert held is not None
        await _add(engine, person, held[0].session_id, ADDRESS, public)
        await say(app.deps.record_store, (PORTAL, person), person=None, ts=1_800_000_000_000,
                  body="generated words", nora=True)
        assert await _eventually(_rung, [ADDRESS]) == [ADDRESS]

        ended = await app.deps.managed_services.registry.drop_sessions(external_id=person)
        assert ended.status.value == "complete" and await _people() == []
    finally:
        run.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await run
        await app.shutdown()
        await engine.dispose()
