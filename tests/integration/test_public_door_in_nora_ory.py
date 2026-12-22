"""Integration tests: the public door as the running Nora serves it, over her own composition, real
Postgres and the pinned Ory stack. Generated placeholders throughout."""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import logging
import socket
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from nora.__main__ import App
from nora.app.public_door_nora import open_public_door
from nora.domain.access_contract import Action, Effect
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import NormalizedMessage
from nora.domain.resource_registry import room_address
from nora.infra.sql.engine import create_sql_engine
from tests.integration.nora_door_world import (
    CHANNEL,
    GROUP,
    GUILD,
    KITCHEN,
    POLICY,
    PORTAL_ORIGIN,
    UNIT,
    Person,
    Transports,
    grant,
    lines,
    nora_config,
    nora_secrets,
    seed_person,
    sent_code,
    serving,
    until,
)
from tests.integration.portal_world import Echo
from tests.integration.public_door_world import ory, titled

pytestmark = pytest.mark.integration

__all__ = ["ory"]


@dataclass
class Nora:
    app: App
    transports: Transports
    person: Person
    http: aiohttp.ClientSession

    @property
    def base(self) -> str:
        door = self.app._public_door
        assert door is not None, "the public door is not open"
        return f"http://127.0.0.1:{door.port}"

    async def get(self, path: str, token: str) -> tuple[int, Any]:
        async with self.http.get(f"{self.base}{path}",
                                 headers={"Authorization": f"Bearer {token}"}) as resp:
            return resp.status, json.loads(await resp.text() or "null")

    async def post(self, path: str, body: dict[str, Any], **headers: str) -> aiohttp.ClientResponse:
        async with self.http.post(f"{self.base}{path}", json=body, headers=headers) as resp:
            await resp.read()
            return resp


Opened = Callable[..., AbstractAsyncContextManager[Nora]]


@pytest.fixture
def nora(
    example_config_path: Path, tmp_path: Path, ory: Any, aiohttp_server: Any,
    monkeypatch: pytest.MonkeyPatch, clean_pg_url: str,
) -> Opened:
    """Compose Nora with `[api.public]` changed as asked, and open her doors."""
    return functools.partial(_nora, example_config_path, tmp_path, ory, aiohttp_server,
                             monkeypatch)


@asynccontextmanager
async def _nora(
    example_config_path: Path, tmp_path: Path, ory: Any, aiohttp_server: Any,
    monkeypatch: pytest.MonkeyPatch, **door: Any,
) -> AsyncIterator[Nora]:
    transports = Transports()
    signal = await aiohttp_server(transports.signal())
    discord = await aiohttp_server(transports.discord())
    nora_secrets(monkeypatch)
    config = nora_config(example_config_path, tmp_path, ory,
                         signal_url=str(signal.make_url("")).rstrip("/"),
                         discord_url=str(discord.make_url("")).rstrip("/"), **door)
    async with serving(config) as app, aiohttp.ClientSession() as http:
        person = await seed_person(app, ory)
        yield Nora(app, transports, person, http)


async def sign_in(world: Nora) -> str:
    """Ask for a code, let Nora send it through her Signal, and redeem it: the session's token."""
    origin = {"Origin": PORTAL_ORIGIN}
    asked = await world.post("/v1/sign-in/code",
                             {"platform": "signal", "account": world.person.signal_uuid}, **origin)
    assert asked.status == 202
    challenge = json.loads(await asked.text())["challenge_id"]
    otp = world.app.deps.otp

    async def _sent() -> bool:
        await otp.send_waiting()
        return any("sign-in code" in s.get("message", "") for s in world.transports.sends)

    await until(_sent)
    redeemed = await world.post("/v1/sign-in/session",
                                {"challenge_id": challenge,
                                 "code": sent_code(world.transports.sends)}, **origin)
    assert redeemed.status == 200
    return redeemed.cookies[SESSION_COOKIE_NAME].value


async def test_a_person_signs_in_with_a_code_she_sent_reads_and_is_answered(
    nora: Opened,
) -> None:
    async with nora() as world:
        token = await sign_in(world)
        # A document in a room only the server's live listing names.
        await world.app.deps.documents.create(
            document_id=uuid.uuid4(), platform="discord", conversation_id=f"{GUILD}/{CHANNEL}",
            created_by=world.person.person_id, revision=titled("Zone plans"))

        status, rooms = await world.get("/v1/management/rooms", token)
        assert status == 200, rooms
        assert {r["name"] for r in rooms["payload"]["items"]} >= {"Family", "general"}
        status, documents = await world.get("/v1/files/documents", token)
        assert (status, [d["title"] for d in documents["payload"]["items"]]) == (
            200, ["Zone plans"])
        for path in (f"/v1/graph/threads?unit={UNIT}", "/v1/graph/messages?room=accounts",
                     "/v1/files/exports", f"/v1/graph/claims?unit={UNIT}"):
            status, body = await world.get(path, token)
            assert (status, body["outcome"]) == (200, "ok"), (path, body)

        stream = asyncio.ensure_future(_stream(world, token))
        await asyncio.sleep(0.5)  # its baseline is taken before the message is sent
        sent = await world.post("/v1/intake/operations",
                                {"id": str(uuid.uuid4()), "kind": "message", "text": "Fixture?"},
                                Authorization=f"Bearer {token}")
        assert sent.status == 200, await sent.text()

        runner = world.app.deps.bridge_runtime.runner
        world.app.deps.engagement._runner = model = Echo()
        work = await runner._claim_next(frozenset({"turn"}))
        assert work is not None
        await runner._execute(work)
        assert model.invocations == 1

        status, messages = await world.get("/v1/graph/messages?room=portal", token)
        assert status == 200, messages
        mine = [m for m in messages["payload"]["items"] if m["said_by"] == "person"]
        assert [m["answer"]["state"] for m in mine] == ["answered"]
        told = await stream
    assert any(event.get("collection") == "messages" for event in told), told


async def _stream(world: Nora, token: str) -> list[dict[str, Any]]:
    """What the change stream tells within a few seconds of opening."""
    got = b""
    async with world.http.get(f"{world.base}/v1/changes",
                              headers={"Authorization": f"Bearer {token}"}) as resp:
        assert resp.status == 200
        try:
            async with asyncio.timeout(6):
                async for chunk in resp.content.iter_any():
                    got += chunk
        except TimeoutError:
            pass
    return lines(got)



def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _listening(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


@pytest.mark.parametrize("served_by", ["nobody", "public-door"])
async def test_a_door_nora_does_not_serve_opens_no_listener(
    nora: Opened, served_by: str,
) -> None:
    port = _free_port()
    async with nora(served_by=served_by, port=port) as world:
        assert world.app._public_door is None
        assert not _listening(port)


async def _answers_on_signal(world: Nora) -> None:
    """Her dispatcher takes a tagged group message and her reply goes out through Signal."""
    await grant(world.app, world.person.person_id, Action.SPEAK, room_address(*GROUP))
    world.app.deps.engagement._runner = Echo()
    background = world.app.deps.background
    loops = len(background)
    await world.app.deps.dispatcher.on_message(NormalizedMessage(
        platform=GROUP[0], conversation_id=GROUP[1], conversation_type="group",
        sender_id=world.person.signal_uuid, sender_name="Door Person",
        timestamp=int(time.time() * 1000), body="nora fixture ask", raw={},
        message_id=uuid.uuid4().hex))

    async def _replied() -> bool:
        return any("reply-to-" in s.get("message", "") for s in world.transports.sends)

    async def _settled() -> bool:
        return len(background) <= loops

    await until(_replied)
    await until(_settled)  # what the turn spawned has finished before she stops


@pytest.mark.parametrize(("door", "reason"), [
    ({"port": "taken"}, "public api door not opened on port"),
    ({"portal_origin": "https://portal.example/a-path"}, "[api.public] portal_origin:"),
    ({"portal_origin": ""}, "[api.public] portal_origin is unset"),
], ids=["port taken", "a part that raises", "no origin"])
async def test_a_door_that_cannot_open_leaves_nora_answering_and_says_why_once(
    nora: Opened, caplog: pytest.LogCaptureFixture, clean_pg_url: str, door: dict[str, Any],
    reason: str,
) -> None:
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen()
    if door.get("port") == "taken":
        door = {"port": int(held.getsockname()[1])}
    # Her logging is set up as she starts; the door's own logger is heard from the first line.
    logging.getLogger("nora.app.public_door_nora").addHandler(caplog.handler)
    with held:
        async with nora(**door) as world:
            assert world.app._public_door is None
            await _answers_on_signal(world)
    logging.getLogger("nora.app.public_door_nora").removeHandler(caplog.handler)
    said = [r.getMessage() for r in caplog.records if "public api door" in r.getMessage()]

    assert len(said) == 1 and said[0].startswith("public api door not opened"), said
    assert reason in said[0]
    secrets = (clean_pg_url, make_url(clean_pg_url).password or "unset",
               "generated-otp-secret-0123456789", "generated-bridge")
    assert [s for s in secrets if s in said[0]] == []


async def test_the_door_and_nora_ask_one_grant_store(nora: Opened) -> None:
    async with nora() as world:
        door = world.app._public_door
        assert door is not None
        mine = world.app.deps.managed_services
        assert door.parts.shared.managed is mine
        token = await sign_in(world)
        person = world.person.person_id
        room = Scope(ScopeKind.ROOM, room_scope_id(*KITCHEN))

        # Taken away through what the door holds: Nora's next check sees it at once.
        await grant(world.app, person, Action.VIEW, room_address(*KITCHEN), effect=Effect.DENY,
                    services=door.parts.shared.managed)
        assert not (await mine.access.check(scope=room, person_id=person, permit="view")).allowed
        # And the other way round: what Nora withholds, the door's next read withholds.
        await grant(world.app, person, Action.VIEW, room_address(*GROUP), effect=Effect.DENY)
        status, rooms = await world.get("/v1/management/rooms", token)
        assert (status, {r["name"] for r in rooms["payload"]["items"]}) == (200, {"general"})


async def test_a_reload_that_takes_a_room_away_takes_it_from_the_doors_next_read(
    nora: Opened, tmp_path: Path,
) -> None:
    async with nora() as world:
        token = await sign_in(world)
        status, rooms = await world.get("/v1/management/rooms", token)
        assert (status, {r["name"] for r in rooms["payload"]["items"]}) == (
            200, {"Family", "Kitchen", "general"})

        # One room goes, another is renamed, in one reload.
        family = POLICY.index("[[conversations]]")
        kitchen = POLICY.index("[[conversations]]", family + 1)
        (tmp_path / "policy.toml").write_text(
            (POLICY[:family] + POLICY[kitchen:]).replace('"Kitchen"', '"Kitchen Table"'),
            encoding="utf-8")
        await world.app.deps.config_reload.apoll()

        status, rooms = await world.get("/v1/management/rooms", token)
        assert (status, {r["name"] for r in rooms["payload"]["items"]}) == (
            200, {"Kitchen Table", "general"})


async def _door_connections(conn: Any) -> tuple[int, int]:
    """The door's connections to this database, and how many of them wait on a lock."""
    total, waiting = (await conn.execute(sa.text(
        "SELECT count(*), count(*) FILTER (WHERE wait_event_type = 'Lock') "
        "FROM pg_stat_activity WHERE datname = current_database() "
        "AND application_name = 'nora_public_door'"))).one()
    await conn.rollback()  # the activity view is read once per transaction
    return int(total), int(waiting)


async def test_readers_held_by_a_writer_never_take_a_connection_of_a_turn(
    nora: Opened, clean_pg_url: str,
) -> None:
    async with nora(statement_timeout_seconds=5.0) as world:
        token = await sign_in(world)
        engine = create_sql_engine(clean_pg_url)
        seen: list[tuple[int, int]] = []
        try:
            async with engine.connect() as watch, engine.connect() as writer:
                await writer.begin()
                await writer.execute(sa.text("LOCK TABLE documents IN ACCESS EXCLUSIVE MODE"))
                # More readers than her own pool and its overflow hold.
                reads = asyncio.gather(*(world.get("/v1/files/documents", token)
                                         for _ in range(30)))

                async def _held() -> bool:
                    seen.append(await _door_connections(watch))
                    return seen[-1][1] >= 2

                await until(_held)
                # A turn's read on her own engine is answered while the door's readers wait.
                async with asyncio.timeout(2):
                    found = await world.app.deps.managed_services.bindings.person(
                        world.person.person_id)
                seen.append(await _door_connections(watch))
                await writer.commit()
            answers = await reads
        finally:
            await engine.dispose()

    assert found is not None
    assert max(total for total, _ in seen) == 2
    assert {status for status, _ in answers} <= {200, 503}


async def test_stopping_nora_ends_an_open_stream_and_closes_only_what_the_door_built(
    nora: Opened,
) -> None:
    disposed: list[str] = []
    async with nora() as world:
        token = await sign_in(world)
        door = world.app._public_door
        assert door is not None
        for name, engine in (("door", door.engine), ("nora", world.app.deps.audit._engine)):
            sa.event.listen(engine.sync_engine, "engine_disposed",
                            functools.partial(lambda n, _engine: disposed.append(n), name))
        opened = await world.http.get(f"{world.base}/v1/changes",
                                      headers={"Authorization": f"Bearer {token}"})
        assert opened.status == 200
        stream = asyncio.ensure_future(opened.content.read())
        await asyncio.sleep(0.2)
        started = time.monotonic()
        await world.app.shutdown()
        took, closed = time.monotonic() - started, list(disposed)
        async with asyncio.timeout(1):
            await stream  # its end has reached the client
        opened.release()

    assert took < door.close_seconds + 5
    # The door's own engine first, by the door; hers once, by her: nothing it was handed.
    assert closed == ["door", "nora"]


async def test_a_driven_or_replayed_nora_opens_no_door(
    nora: Opened, caplog: pytest.LogCaptureFixture,
) -> None:
    async with nora(served_by="nobody") as world:
        cfg = world.app.cfg.model_copy(update={"api": world.app.cfg.api.model_copy(update={
            "public": world.app.cfg.api.public.model_copy(update={"served_by": "nora"})})})
        caplog.set_level(logging.INFO, logger="nora.app.public_door_nora")
        logging.getLogger("nora.app.public_door_nora").addHandler(caplog.handler)
        replayed = dataclasses.replace(world.app.deps, clock=lambda: datetime.now(UTC))
        for deps, driven in ((world.app.deps, True), (replayed, False)):
            assert await open_public_door(cfg, deps, driven=driven) is None
        # The same Nora, neither driven nor replayed, opens it.
        opened = await open_public_door(cfg, world.app.deps, driven=False)
        assert opened is not None
        await opened.aclose()
        logging.getLogger("nora.app.public_door_nora").removeHandler(caplog.handler)
    said = [r.getMessage() for r in caplog.records
            if "public api door not opened" in r.getMessage()]
    assert said == ["public api door not opened: this Nora is driven or replayed"] * 2
