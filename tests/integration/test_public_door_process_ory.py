"""Integration tests: the public door's own process over real Postgres and the pinned Ory stack:
readiness, a dependency that fails, a schema behind or ahead, a policy reload, its share of the
database, and what it logs."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from sqlalchemy.engine import make_url

from nora.app.public_door_process import PublicDoorProcess, PublicDoorStartupError
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.changes import media_changed
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.media import SOCIAL_MEDIA_SOURCE, MediaBlob, media_json
from nora.infra.ory import KratosClient, KratosProviderClient
from nora.infra.sql import engine as engine_module
from nora.infra.sql.audit_log_reads import SqlAuditReads, Viewer
from nora.infra.sql.changes import LISTENER_NAME, publish
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.migrations_runner import alembic_config, head_revision
from nora.infra.sql.schema import MEDIA_OBJECTS, MESSAGES, SOCIAL_ITEM
from nora.infra.sql.schema_gallery import SMALL_COPY
from tests.builders import override_config
from tests.integration.managed_ory import _docker, hydra_service
from tests.integration.public_door_world import (
    POLICY,
    ROOM,
    UNIT,
    door_config,
    door_world,
    ory,
    started,
    until_ready,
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


async def _head(process: Any, path: str) -> tuple[int, bytes]:
    async with aiohttp.ClientSession() as http, http.head(
            f"http://127.0.0.1:{process.port}{path}") as resp:
        return resp.status, await resp.read()


async def _until(condition: Any, *, seconds: float = 15.0) -> None:
    """Ask `condition` until it holds, failing after `seconds`."""
    deadline = time.monotonic() + seconds
    while not await condition():
        assert time.monotonic() < deadline, "the condition never held"
        await asyncio.sleep(0.1)


async def test_a_database_down_at_start_leaves_the_door_listening_and_not_ready(
    example_config: Any, tmp_path: Path, ory: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://door:generated@127.0.0.1:9/none")
    async with started(door_config(example_config, tmp_path, ory)) as process:
        assert await _ready_answer(process) == (503, {"ready": False})
        assert await _head(process, "/ready") == (503, b"")
        assert await _head(process, "/live") == (200, b"")
        async with aiohttp.ClientSession() as http, http.get(
                f"http://127.0.0.1:{process.port}/v1/files/documents",
                headers={"Authorization": "Bearer generated"}) as resp:
            assert resp.status == 503


async def test_the_running_process_gives_kratos_the_accounts_that_sign_people_in(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory)
    cfg = override_config(cfg, {"identity.managed": cfg.identity.managed.model_copy(
        update={"sign_in_providers": ("discord",)})})
    person, account = f"generated-{uuid.uuid4().hex[:8]}", str(uuid.uuid4().int)[:18]
    async with aiohttp.ClientSession() as http:
        _, identity = await KratosClient(http, ory.kratos_admin).create_identity(
            external_id=person)
        assert identity is not None
        engine = create_sql_engine(clean_pg_url)
        try:
            await SqlBindingStore(engine).register(
                person=ManagedPerson(person, PersonLifecycle.ACTIVE,
                                     kratos_identity_id=identity.kratos_identity_id),
                account=ManagedAccount(
                    account_id=str(uuid.uuid4()), person_id=person, platform="discord",
                    identifiers=frozenset({Identifier("discord", "user_id", account)}),
                    state=AccountState.BOUND))
        finally:
            await engine.dispose()
        held = KratosProviderClient(http, ory.kratos_public, ory.kratos_admin)

        async def _given() -> bool:
            _, found = await held.accounts_of(person)
            return found is not None and found.accounts == {("discord", account)}

        process = PublicDoorProcess(cfg)
        running = asyncio.ensure_future(process.run())
        try:
            await _until(_given)
        finally:
            await process.shutdown()
            await asyncio.gather(running, return_exceptions=True)


async def test_a_sign_in_service_down_at_start_is_not_ready_until_it_answers(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory, ory_seconds=2.0)
    kratos = ory.container
    with paused(kratos):
        async with started(cfg) as process:
            assert await _ready_answer(process) == (503, {"ready": False})
    async with started(cfg) as process:
        await until_ready(process)
        assert await _ready_answer(process) == (200, {"ready": True})


async def test_a_dependency_down_later_is_unavailable_and_served_again_when_it_returns(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory, ory_seconds=2.0)
    async with door_world(cfg, clean_pg_url) as world:
        assert (await world.get("/v1/files/documents", headers=world.headers))[0] == 200
        async def served() -> bool:
            status, body = await world.get("/v1/files/documents", headers=world.headers)
            return status == 200 and [d["title"] for d in body["payload"]["items"]] == ["Plans"]

        with paused(ory.container):
            assert not await world.process.readiness.check()
            status, _ = await world.get("/v1/files/documents", headers=world.headers)
            assert status == 503
            assert (await world.get("/ready"))[0] == 503
        await until_ready(world.process)
        assert await served()


async def test_a_schema_behind_the_head_it_was_built_for_is_not_ready(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    head = head_revision()
    behind = ScriptDirectory.from_config(alembic_config(clean_pg_url)).get_revision(head)
    engine = create_sql_engine(clean_pg_url)
    try:
        async with started(door_config(example_config, tmp_path, ory)) as process:
            await until_ready(process)
            async with engine.begin() as conn:
                await conn.execute(sa.text("UPDATE alembic_version SET version_num = :v"),
                                   {"v": behind.down_revision})
            for _ in range(3):
                assert not await process.readiness.check()
            assert await _ready_answer(process) == (503, {"ready": False})
        assert sum("run `nora migrate`" in r.getMessage() for r in caplog.records) == 1
    finally:
        await engine.dispose()


async def _post(conn: Any, person: str) -> None:
    """A held picture post of `person` in the unit, as the poller leaves it."""
    now, sha = datetime.now(UTC), "c" * 64
    scope = {"graph_id": "social_item:door", "unit": UNIT}
    await conn.execute(sa.insert(REGISTRY).values(id="social_item:door", unit=UNIT, kind="item"))
    await conn.execute(sa.insert(MEDIA_OBJECTS).values(
        sha256=sha, size=9, media_type="image/jpeg", source=SOCIAL_MEDIA_SOURCE, provenance={},
        description="", created_at_ms=0))
    await conn.execute(sa.insert(SOCIAL_ITEM).values(
        **scope, network="instagram", item_id="door-post", person=person,
        account="generated-account", source_kind="post", taken_at=now, seen_at=now, origin="poll",
        media_ref=sha))


async def test_the_door_shows_a_units_posts_and_tells_of_their_copies_and_makes_none(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    config = override_config(
        door_config(example_config, tmp_path, ory), {"media.recognition.enabled": True})
    async with door_world(config, clean_pg_url) as world:
        engine = create_sql_engine(clean_pg_url)
        try:
            async with world.http.get(f"{world.base}/v1/changes", headers=world.headers) as stream:
                async with engine.begin() as conn:
                    await _post(conn, world.person)
                    await publish(conn, media_changed(UNIT))
                async with asyncio.timeout(15):
                    while b'"collection":"media"' not in await stream.content.readline():
                        pass
            status, body = await world.get(
                f"/v1/files/media?unit={UNIT}", headers=world.headers)
            _, marks = await world.get(
                f"/v1/files/media/{body['payload']['items'][0]['id']}/marks",
                headers=world.headers)
            _, references = await world.get(
                f"/v1/files/references?unit={UNIT}", headers=world.headers)
            async with engine.connect() as conn:
                made = await conn.scalar(sa.select(sa.func.count()).select_from(SMALL_COPY))
        finally:
            await engine.dispose()
    assert (status, body["outcome"]) == (200, "ok"), body
    [item] = body["payload"]["items"]
    assert (item["kind"], item["small"], item["people"]) == ("picture", None, [])
    assert made == 0
    # This door holds no files, so it could not look; whose references there are it can read.
    assert (marks["outcome"], marks["payload"]["items"], marks["payload"]["complete"]) == (
        "ok", [], False)
    assert (references["outcome"], references["payload"]["items"]) == ("ok", [])


async def test_the_door_shows_a_room_the_files_sent_in_it(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    async with door_world(door_config(example_config, tmp_path, ory), clean_pg_url) as world:
        engine, at = create_sql_engine(clean_pg_url), datetime.now(UTC)
        item = "item:" + "a" * 64  # As a message is registered.
        try:
            async with engine.begin() as conn:
                await conn.execute(sa.insert(REGISTRY).values(
                    id=item, unit=UNIT, kind="item"))
                await conn.execute(sa.insert(MESSAGES).values(
                    graph_id=item, unit=UNIT, platform=ROOM[0], conversation_id=ROOM[1],
                    conversation_type="group", origin_room=f"{ROOM[0]}:{ROOM[1]}",
                    sender_id="generated-sender", person_id=world.person,
                    ts=int(at.timestamp() * 1000), occurred_at=at, asserted_at=at, valid_from=at,
                    body="[document]", raw_json="{}", media_json=media_json(
                        (MediaBlob("d" * 64, "application/pdf", 9, "plan.pdf"),))))
        finally:
            await engine.dispose()
        _, rooms = await world.get("/v1/management/rooms", headers=world.headers)
        [room] = rooms["payload"]["items"]
        status, body = await world.get(
            f"/v1/files/attachments?unit={UNIT}&room={room['id']}", headers=world.headers)
        for shown in body["payload"]["items"]:
            _, alone = await world.get(
                f"/v1/files/attachments/{shown['id']}", headers=world.headers)
            assert alone["payload"] == shown
        for path in ("documents", "exports"):
            one = await world.get(f"/v1/files/{path}?room={room['id']}", headers=world.headers)
            assert (one[0], one[1]["outcome"]) == (200, "ok"), one
    assert (status, body["outcome"]) == (200, "ok"), body
    assert body["payload"]["complete"]
    [file] = body["payload"]["items"]
    assert (file["name"], file["sent_by"]) == (
        "plan.pdf", {"id": world.person, "name": "Door Person"})
    assert file["source"]["room"] == {"id": room["id"], "name": room["name"]}


async def test_a_schema_ahead_of_the_door_is_ready_and_said_once(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A deploy migrates first: the door it has not replaced yet keeps serving."""
    engine = create_sql_engine(clean_pg_url)
    newer = "9999_from_a_newer_build"
    try:
        async with started(door_config(example_config, tmp_path, ory)) as process:
            await until_ready(process)
            async with engine.begin() as conn:
                await conn.execute(sa.text("UPDATE alembic_version SET version_num = :v"),
                                   {"v": newer})
            for _ in range(3):
                await until_ready(process)
            assert await _ready_answer(process) == (200, {"ready": True})
            async with engine.connect() as conn:
                found = await conn.scalar(sa.text("SELECT version_num FROM alembic_version"))
            assert found == newer
        assert [r.levelno for r in caplog.records if newer in r.getMessage()] == [logging.WARNING]
    finally:
        await engine.dispose()


async def test_every_pool_of_the_door_closes_its_connections_after_use_when_told(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every engine the door opens is caught as it is made, so a new pool is held to it too."""
    monkeypatch.setenv("NORA_OTP_SECRET", "generated-otp-secret-0123456789")
    create, made = engine_module.create_async_engine, []

    def caught(*args: Any, **kwargs: Any) -> Any:
        made.append(create(*args, **kwargs))
        return made[-1]

    monkeypatch.setattr(engine_module, "create_async_engine", caught)
    cfg = override_config(door_config(example_config, tmp_path, ory), {
        "store.keep_connections": False, "otp.enabled": True})
    async with started(cfg):
        names = set()
        for engine in made:
            used = []
            for _ in range(2):
                async with engine.connect() as conn:
                    used.append((await conn.execute(sa.text(
                        "SELECT pg_backend_pid(), current_setting('application_name')"))).one())
            assert used[0][0] != used[1][0], used[0][1]
            names.add(used[0][1])
    assert {"nora_public_door", "nora_public_door_identity", "nora_public_door_ready",
            "nora_public_door_lock"} < names
    assert len(names) == len(made) == 5


def test_the_door_refuses_an_address_it_cannot_read_without_repeating_it(
    example_config: Any, tmp_path: Path, ory: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://door:open@hunter2@db/nora")
    with pytest.raises(PublicDoorStartupError, match="%40") as refusal:
        PublicDoorProcess(door_config(example_config, tmp_path, ory))
    assert "hunter2" not in str(refusal.value)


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
        async with world.process.parts.documents._engine.connect() as conn:
            assert await conn.scalar(sa.text("SHOW statement_timeout")) == "500ms"
        engine = create_sql_engine(clean_pg_url)
        try:
            async with engine.begin() as conn:
                # A writer holds the table until the door has answered.
                await conn.execute(sa.text("LOCK TABLE documents IN ACCESS EXCLUSIVE MODE"))
                status, body = await world.get("/v1/files/documents", headers=world.headers,
                                               timeout=aiohttp.ClientTimeout(total=60))
        finally:
            await engine.dispose()
    assert (status, body["outcome"]) == (503, "unavailable")


async def _connections(conn: Any) -> dict[str, int]:
    """This database's connections by application name, and how many wait on a lock."""
    # pg_stat_activity is cached until the transaction ends; each sample must read it anew.
    await conn.execute(sa.text("SELECT pg_stat_clear_snapshot()"))
    rows = (await conn.execute(sa.text(
        "SELECT application_name, count(*), count(*) FILTER (WHERE wait_event_type = 'Lock') "
        "FROM pg_stat_activity WHERE datname = current_database() GROUP BY application_name",
    ))).all()
    counts = {name: total for name, total, _ in rows}
    counts["waiting"] = sum(waiting for name, _, waiting in rows if name == "nora_public_door")
    return counts


async def test_requests_held_by_a_writer_never_grow_the_pool_and_readiness_still_answers(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory, pool_size=2,
                      statement_timeout_seconds=5.0)
    async with door_world(cfg, clean_pg_url) as world:
        engine = create_sql_engine(clean_pg_url)
        seen: list[dict[str, int]] = []
        try:
            async with engine.connect() as watch, engine.connect() as writer:
                await writer.begin()
                await writer.execute(sa.text("LOCK TABLE documents IN ACCESS EXCLUSIVE MODE"))
                reads = asyncio.gather(*(
                    world.get("/v1/files/documents", headers=world.headers)
                    for _ in range(50)))

                async def _held() -> bool:
                    seen.append(await _connections(watch))
                    return seen[-1]["waiting"] >= 2

                await _until(_held)
                for _ in range(5):
                    await asyncio.sleep(0.1)
                    seen.append(await _connections(watch))
                ready = await world.process.readiness.check()
                await writer.commit()
            answers = await reads
        finally:
            await engine.dispose()

    assert max(c.get("nora_public_door", 0) for c in seen) == 2
    assert {c.get(LISTENER_NAME, 0) for c in seen} == {1}
    assert max(c.get("nora_public_door_ready", 0) for c in seen) <= 1
    assert ready
    statuses = {status for status, _ in answers}
    assert 200 in statuses and statuses <= {200, 503}


async def test_run_brings_readiness_back_and_a_policy_change_in(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
) -> None:
    cfg = door_config(example_config, tmp_path, ory, ory_seconds=2.0)
    process = PublicDoorProcess(cfg, readiness_seconds=0.2, reload_seconds=0.2)
    running: asyncio.Task[None] | None = None
    try:
        with paused(ory.container):
            running = asyncio.ensure_future(process.run())

            async def _listening() -> bool:
                return process.listening

            await _until(_listening)
            assert await _ready_answer(process) == (503, {"ready": False})

        async def _ready() -> bool:
            return (await _ready_answer(process))[0] == 200

        await _until(_ready)
        cfg.policy_file.write_text(POLICY.replace('"Family"', '"Family Home"'), encoding="utf-8")

        async def _relabelled() -> bool:
            return [room.label for room in process.parts.policy.rooms()] == ["Family Home"]

        await _until(_relabelled)
    finally:
        if running is not None:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        await process.shutdown()


async def test_no_log_line_names_a_key_a_credentialed_url_a_person_or_a_session(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    cfg = door_config(example_config, tmp_path, ory, ory_seconds=2.0)
    async with door_world(cfg, clean_pg_url) as world:
        with paused(ory.container):
            assert not await world.process.readiness.check()
            await world.get("/v1/files/documents", headers=world.headers)
        await until_ready(world.process)
        secrets = (world.token, world.person, clean_pg_url,
                   make_url(clean_pg_url).password or "unset")
    logged = "\n".join(record.getMessage() for record in caplog.records)

    assert "public door not ready: kratos" in logged
    assert "public door stopped" in logged
    assert [s for s in secrets if s in logged] == []


async def _allow_a_client(world: Any, hydra: Any) -> str:
    """The person allows a command line in the browser; its id at the issuer."""
    # That module takes `paused` from here.
    from tests.integration.test_client_sign_in_ory import DEVICE_GRANT, _Browser

    # Whoever manages needs a proof they set up, which this person has not.
    room = ResourceAddress(ResourceKind.GROUP_ROOM, f"{ROOM[0]}/{ROOM[1]}")
    managed = world.process.parts.shared.managed
    assert (await managed.statements.change(operation_id="generated-release", release=(
        Statement(Identity(world.person), Action.MANAGE_GRANTS, room, Effect.ALLOW, authored()),
    ))).status is OutcomeStatus.COMPLETE

    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as http:
        browser = _Browser(http, world.base, world.token)
        async with http.post(f"{hydra.public_url}/oauth2/register", json={
                "grant_types": [DEVICE_GRANT], "token_endpoint_auth_method": "none",
                "scope": "offline_access", "audience": ["https://nora.example"]}) as resp:
            client: str = (await resp.json())["client_id"]
        async with http.post(f"{hydra.public_url}/oauth2/device/auth", data={
                "client_id": client, "audience": "https://nora.example"}) as resp:
            flow = await resp.json()
        consent = await browser.to_consent(flow["verification_uri"], flow["user_code"])
        status, said = await browser.post(
            "decision", {"challenge": consent, "client_id": client, "approve": True})
        assert status == 200, said
    return client


async def test_the_door_takes_its_issuer_from_its_settings_and_stays_ready_without_it(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", clean_pg_url)
    with hydra_service() as hydra:
        cfg = door_config(example_config, tmp_path, ory, url="https://nora.example",
                          issuer_url=hydra.public_url)
        managed = cfg.identity.managed.model_copy(update={"hydra_admin_url": hydra.admin_url})
        async with door_world(override_config(cfg, {"identity.managed": managed}),
                              clean_pg_url) as world:
            status, named = await world.get("/.well-known/oauth-protected-resource")
            assert (status, named["resource"], named["authorization_servers"]) == (
                200, "https://nora.example", [hydra.public_url])
            listed = "/v1/management/client-sign-ins"
            client = {"Authorization": "Bearer ory_at_invented"}
            assert (await world.get(listed, headers=world.headers))[1]["outcome"] == "ok"
            assert (await world.get(listed, headers=client))[0] == 401
            allowed = await _allow_a_client(world, hydra)
            # An ending is told on the door's own stream, as the door is built.
            async with world.http.get(f"{world.base}/v1/changes", headers=world.headers) as stream:
                assert stream.status == 200
                await world.process.parts.shared.managed.bindings.end_client_sign_ins(world.person)
                told = b""
                while b"data:" not in told:
                    told = await asyncio.wait_for(stream.content.readuntil(b"\n\n"), 15)
                assert b'"collection":"client-sign-ins"' in told
            _docker("stop", "-t", "0", hydra.container)
            assert (await world.get(listed, headers=client))[0] == 503
            assert (await world.get(listed, headers=world.headers))[1]["outcome"] == "unavailable"
            assert (await world.get("/v1/management/sessions", headers=world.headers))[0] == 200
            await until_ready(world.process)
    # What was still to be entered in the audit log was, before the door let go of its pool.
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    try:
        reads = SqlAuditReads(engine)
        seen = await reads.logged_entries(Viewer(person=world.person), limit=9)
        assert [(e.kind, e.actor, e.targets) for e in seen] == [
            ("sign_in.client_approved", "person", (allowed,))]
        assert await reads.logged_entries(Viewer(instance=True), limit=9) == []
    finally:
        await engine.dispose()
