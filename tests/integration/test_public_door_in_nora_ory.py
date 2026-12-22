"""Integration tests: the public door as the running Nora serves it, over her own composition, real
Postgres and the pinned Ory stack. Generated placeholders throughout."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import json
import logging
import socket
import threading
import time
import types
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import boto3
import pytest
import sqlalchemy as sa
from botocore.client import BaseClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.__main__ import App
from nora.app import door_share
from nora.app.door_share import FILE_READS, PERMITS
from nora.app.public_door_nora import FINISH_SECONDS, OPEN_SECONDS, NoraDoor, open_public_door
from nora.config_reload import LivePolicy
from nora.documents.app.media import encode_blob_key
from nora.domain.access_contract import Action, Effect
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.lineage import PORTAL
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.models import NormalizedMessage
from nora.domain.resource_registry import room_address
from nora.infra.blobs.cipher import BlobCipher
from nora.infra.blobs.rustfs import RustfsBlobStore
from nora.infra.sql.changes import LISTENER_NAME
from nora.infra.sql.documents import SqlDocumentStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.schema_otp import OTP_CHALLENGE
from nora.policy import Policy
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
from tests.integration.public_door_world import ory, paused, titled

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


async def sign_in(world: Nora, person: Person | None = None) -> str:
    """Ask for a code for `person`, else the world's, let Nora send it through her Signal, and
    redeem it: the session's token."""
    origin = {"Origin": PORTAL_ORIGIN}
    account = (person or world.person).signal_uuid
    world.transports.sends.clear()
    asked = await world.post("/v1/sign-in/code",
                             {"platform": "signal", "account": account}, **origin)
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
    ({"raises": True}, "public api door not opened: a part failed (RuntimeError)"),
    ({"portal_origin": "https://portal.example/a-path"}, "[api.public] portal_origin:"),
    ({"portal_origin": ""}, "[api.public] portal_origin is unset"),
], ids=["port taken", "a part that raises", "a malformed origin", "no origin"])
async def test_a_door_that_cannot_open_leaves_nora_answering_and_says_why_once(
    nora: Opened, caplog: pytest.LogCaptureFixture, clean_pg_url: str, door: dict[str, Any],
    reason: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen()
    if door.get("port") == "taken":
        door = {"port": int(held.getsockname()[1])}
    if door.pop("raises", False):
        async def _raising(*_args: Any, **_kwargs: Any) -> Any:
            # A fault injected where the parts are built: its words name the database and key.
            raise RuntimeError(f"could not reach {clean_pg_url}")

        monkeypatch.setattr("nora.app.public_door_nora.open_door_parts", _raising)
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


async def _she_answers_promptly(world: Nora, *, within: float = 1.5) -> None:
    """A turn's read on her engine and her grant check each answer within `within` seconds."""
    mine = world.app.deps.managed_services
    person = world.person.person_id
    async with asyncio.timeout(within):
        assert await mine.bindings.person(person) is not None
    async with asyncio.timeout(within):
        checked = await mine.access.check(
            scope=Scope(ScopeKind.ROOM, room_scope_id(*GROUP)), person_id=person, permit="view")
    assert checked.allowed


async def test_redeems_held_behind_a_lock_take_nothing_of_hers(
    nora: Opened, clean_pg_url: str,
) -> None:
    async with nora(statement_timeout_seconds=6.0) as world:
        origin = {"Origin": PORTAL_ORIGIN}
        asked = await world.post("/v1/sign-in/code", {"platform": "signal",
                                                      "account": world.person.signal_uuid},
                                 **origin)
        challenge = json.loads(await asked.text())["challenge_id"]

        async def _recorded() -> bool:
            async with engine.connect() as conn:
                return bool((await conn.execute(sa.select(OTP_CHALLENGE.c.challenge_id).where(
                    OTP_CHALLENGE.c.challenge_id == uuid.UUID(challenge)))).first())

        engine = create_sql_engine(clean_pg_url)
        try:
            await until(_recorded)
            async with engine.connect() as writer:
                await writer.begin()
                await writer.execute(sa.select(OTP_CHALLENGE.c.challenge_id).where(
                    OTP_CHALLENGE.c.challenge_id == uuid.UUID(challenge)).with_for_update())
                # More redeems than her pool and its overflow hold, each waiting on the lock.
                redeems = asyncio.gather(*(
                    world.post("/v1/sign-in/session", {"challenge_id": challenge,
                                                       "code": f"{n:06d}"}, **origin)
                    for n in range(30)))
                await asyncio.sleep(1.0)
                await _she_answers_promptly(world)
                await writer.rollback()
            answered = await redeems
        finally:
            await engine.dispose()
    assert {resp.status for resp in answered} <= {401, 503}


async def test_callers_kratos_cannot_answer_take_nothing_of_hers(
    nora: Opened, ory: Any,
) -> None:
    kratos = next(name for name in ory.containers if "kratos" in name)
    async with nora() as world:
        with paused(kratos):
            # More than her Ory session's connections, each a token Kratos never answers for.
            bogus = asyncio.gather(*(world.get("/v1/files/documents", f"generated-bogus-{n}")
                                     for n in range(150)))
            await asyncio.sleep(0.5)
            # What the callers hold of her Ory session's connections (aiohttp keeps no public
            # count); a busy one may still serve her from an idle connection, so it is counted.
            held = len(world.app.deps.managed_session.connector._acquired)
            await _she_answers_promptly(world)
            answered = await bogus
    assert held <= PERMITS
    assert {status for status, _ in answered} <= {401, 503}


async def _lock_portal_room(writer: Any, person: str) -> None:
    """Take her portal room's lock for `person`, as a turn writing there holds it."""
    await writer.execute(sa.select(sa.func.pg_advisory_xact_lock(
        sa.func.hashtextextended(sa.func.jsonb_build_array(
            UNIT, PORTAL, person).cast(sa.Text), 100213))))


async def test_portal_messages_beyond_the_doors_writes_wait_then_record_nothing(
    nora: Opened, clean_pg_url: str,
) -> None:
    async with nora(statement_timeout_seconds=2.0) as world:
        token = await sign_in(world)
        person = world.person.person_id
        engine = create_sql_engine(clean_pg_url)
        try:
            async with engine.connect() as writer:
                await writer.begin()
                await _lock_portal_room(writer, person)
                sends = asyncio.gather(*(world.post(
                    "/v1/intake/operations",
                    {"id": str(uuid.uuid4()), "kind": "message", "text": f"Fixture {n}?"},
                    Authorization=f"Bearer {token}") for n in range(3)))
                await asyncio.sleep(3.0)
                await _she_answers_promptly(world)
                await writer.commit()
            statuses = sorted(resp.status for resp in await sends)
            async with engine.connect() as conn:
                recorded = (await conn.execute(sa.select(sa.func.count()).select_from(
                    MESSAGES).where(MESSAGES.c.platform == PORTAL,
                                    MESSAGES.c.is_nora == 0))).scalar_one()
        finally:
            await engine.dispose()
    # One is written once the room is free; the others waited, unavailable, with nothing kept.
    assert (statuses, recorded) == ([200, 503, 503], 1)


async def test_a_cancel_while_opening_leaves_nothing_open(
    nora: Opened, clean_pg_url: str,
) -> None:
    async with nora(served_by="nobody") as world:
        cfg = world.app.cfg.model_copy(update={"api": world.app.cfg.api.model_copy(update={
            "public": world.app.cfg.api.public.model_copy(update={"served_by": "nora"})})})
        engine = create_sql_engine(clean_pg_url)
        try:
            for steps in range(0, 60, 3):
                opening = asyncio.ensure_future(open_public_door(cfg, world.app.deps,
                                                                 driven=False))
                for _ in range(steps):
                    await asyncio.sleep(0)
                opening.cancel()
                done = await asyncio.gather(opening, return_exceptions=True)
                # The cancel comes out, unless the door had opened before it came.
                assert isinstance(done[0], (asyncio.CancelledError, NoraDoor)), (steps, done)
                if isinstance(done[0], NoraDoor):
                    await done[0].aclose()
                await asyncio.sleep(0.6)  # a listener left behind would have connected by now
                async with engine.connect() as conn:
                    left = (await conn.execute(sa.text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                        " AND application_name IN (:door, :listener)"),
                        {"door": "nora_public_door", "listener": LISTENER_NAME})).scalar_one()
                assert left == 0, steps
        finally:
            await engine.dispose()


async def test_a_handler_past_the_closing_limit_ends_with_the_door_and_opens_nothing(
    nora: Opened, clean_pg_url: str,
) -> None:
    disposed: list[str] = []
    engine = create_sql_engine(clean_pg_url)
    try:
        async with nora(statement_timeout_seconds=30.0) as world, \
                engine.connect() as writer:
            token = await sign_in(world)
            door = world.app._public_door
            assert door is not None and door.parts.sign_in is not None
            sa.event.listen(door.engine.sync_engine, "engine_disposed",
                            lambda _engine: disposed.append("door"))
            await writer.begin()
            await writer.execute(sa.text("LOCK TABLE documents IN ACCESS EXCLUSIVE MODE"))
            held = asyncio.ensure_future(world.get("/v1/files/documents", token))
            await asyncio.sleep(0.5)
            started = time.monotonic()
            await door.aclose()
            took = time.monotonic() - started
            world.app._public_door = None  # closed here; her stop has nothing left to close
            await writer.rollback()
            await asyncio.gather(held, return_exceptions=True)
            with pytest.raises(Exception, match="the public door is closed"):
                async with door.engine.connect():
                    pass
            async with engine.connect() as conn:
                left = (await conn.execute(sa.text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                    "AND application_name = 'nora_public_door'"))).scalar_one()
    finally:
        await engine.dispose()

    assert took < door.close_seconds + 2 * FINISH_SECONDS
    assert door.parts.sign_in._closed
    assert disposed == ["door"]
    assert left == 0  # the connection that handler held is closed as it comes back


async def test_a_database_that_does_not_answer_delays_her_start_by_the_opening_limit_at_most(
    nora: Opened, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    async def _silent(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(30)  # accepts, and never says a word
        writer.close()

    silent = await asyncio.start_server(_silent, "127.0.0.1", 0)
    port = silent.sockets[0].getsockname()[1]
    async with nora(served_by="nobody") as world, silent:
        cfg = world.app.cfg.model_copy(update={"api": world.app.cfg.api.model_copy(update={
            "public": world.app.cfg.api.public.model_copy(update={"served_by": "nora"})})})
        monkeypatch.setenv("DATABASE_URL",
                           f"postgresql+asyncpg://door:generated-secret@127.0.0.1:{port}/none")
        logging.getLogger("nora.app.public_door_nora").addHandler(caplog.handler)
        started = time.monotonic()
        opened = await open_public_door(cfg, world.app.deps, driven=False)
        took = time.monotonic() - started
        logging.getLogger("nora.app.public_door_nora").removeHandler(caplog.handler)
    said = [r.getMessage() for r in caplog.records if "public api door" in r.getMessage()]

    assert opened is None
    assert took < OPEN_SECONDS + 1
    assert said == [f"public api door not opened: opening took over {OPEN_SECONDS} s"]


async def _her_waiting(conn: Any) -> int:
    """Her engine's connections (unnamed) that wait on a lock."""
    waiting = (await conn.execute(sa.text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND application_name = '' AND wait_event_type = 'Lock'"))).scalar_one()
    await conn.rollback()  # the activity view is read once per transaction
    return int(waiting)


async def test_signed_in_callers_held_by_a_writer_on_her_bindings_take_few_of_hers(
    nora: Opened, clean_pg_url: str,
) -> None:
    async with nora(statement_timeout_seconds=6.0) as world:
        token = await sign_in(world)
        engine = create_sql_engine(clean_pg_url)
        seen: list[int] = []
        try:
            async with engine.connect() as watch, engine.connect() as writer:
                await writer.begin()
                await writer.execute(sa.text("LOCK TABLE managed_person IN ACCESS EXCLUSIVE MODE"))
                reads = asyncio.gather(*(world.get("/v1/files/documents", token)
                                         for _ in range(50)))

                async def _held() -> bool:
                    seen.append(await _her_waiting(watch))
                    return seen[-1] >= 1

                await until(_held)
                await asyncio.sleep(1.0)
                seen.append(await _her_waiting(watch))
                # A turn still gets one of her connections at once.
                async with asyncio.timeout(1.5), world.app.deps.audit._engine.connect() as mine:
                    assert (await mine.execute(sa.text("SELECT 1"))).scalar() == 1
                await writer.rollback()
            answered = await reads
        finally:
            await engine.dispose()
    assert max(seen) <= PERMITS
    assert {status for status, _ in answered} <= {200, 503}


#: A portal page's reads, as it sends them at once.
PAGE = ("/v1/management/identities", "/v1/management/rooms", f"/v1/graph/threads?unit={UNIT}",
        "/v1/graph/messages?room=portal", "/v1/files/documents")


async def test_reads_held_on_the_doors_engine_and_a_waiting_message_hold_up_no_one_else(
    nora: Opened, ory: Any, clean_pg_url: str,
) -> None:
    async with nora(statement_timeout_seconds=4.0, pool_size=4) as world:
        held_by = await sign_in(world)
        other = await seed_person(world.app, ory)
        theirs = await sign_in(world, other)
        engine = create_sql_engine(clean_pg_url)
        try:
            async with engine.connect() as watch, engine.connect() as writer:
                await writer.begin()
                await writer.execute(sa.text("LOCK TABLE documents IN ACCESS EXCLUSIVE MODE"))
                await _lock_portal_room(writer, world.person.person_id)
                held = asyncio.gather(
                    world.get("/v1/files/documents", held_by),
                    world.get("/v1/files/documents", held_by),
                    world.post("/v1/intake/operations", {"id": str(uuid.uuid4()),
                               "kind": "message", "text": "Fixture?"},
                               Authorization=f"Bearer {held_by}"))

                async def _all_waiting() -> bool:
                    door_waits = (await _door_connections(watch))[1]
                    return door_waits >= 2 and await _her_waiting(watch) >= 1

                await until(_all_waiting)
                started = time.monotonic()
                # The other person's page, documents aside: that table is the one held.
                answers = await asyncio.gather(*(world.get(PAGE[n % 4], theirs)
                                                 for n in range(10)))
                took = time.monotonic() - started
                await writer.rollback()
            await held
        finally:
            await engine.dispose()
    assert [status for status, _ in answers] == [200] * 10
    assert took < 1.5


#: What a walk of the door's own objects never enters: values, what owns no pool or session, and
#: her policy, which the door reads with calls none of which is a coroutine (nor any of its
#: registry's), so none can wait on a connection: her own loops reload it and list Discord.
_OPAQUE = (str, bytes, int, float, bool, type(None), type, types.ModuleType,
           asyncio.AbstractEventLoop, logging.Logger, Policy, LivePolicy)


def _ungated(root: object, own: set[int]) -> list[str]:
    """Each path from `root` to a pool or session not the door's own that passes no gate."""
    found: list[str] = []
    seen: set[int] = set()
    stack: list[tuple[object, str]] = [(root, "door")]
    while stack:
        held, path = stack.pop()
        if id(held) in seen or id(held) in own or isinstance(held, _OPAQUE):
            continue
        seen.add(id(held))
        if isinstance(held, (AsyncEngine, sa.Engine, aiohttp.ClientSession, BaseClient,
                             RustfsBlobStore)):
            found.append(path)
        elif not _a_gate(held):
            stack.extend(_parts_of(held, path))
    return found


def _a_gate(held: object) -> bool:
    """One of the share's gates, which ends a path: a part it wraps, or a call it holds."""
    code = getattr(held, "__code__", None)
    return (type(held).__module__ == door_share.__name__
            or (code is not None and code.co_filename == door_share.__file__))


def _parts_of(held: object, path: str) -> list[tuple[object, str]]:
    if isinstance(held, dict):
        return [(value, f"{path}[{key!r}]") for key, value in held.items()]
    if isinstance(held, (list, tuple, set, frozenset)):
        return [(value, f"{path}[{n}]") for n, value in enumerate(held)]
    if isinstance(held, functools.partial):
        return [(held.func, path), *((arg, f"{path}()") for arg in held.args),
                *((value, f"{path}({key}=)") for key, value in held.keywords.items())]
    if isinstance(held, types.MethodType):
        return [(held.__self__, path), (held.__func__, path)]
    if isinstance(held, types.FunctionType):
        cells = []
        for name, cell in zip(held.__code__.co_freevars, held.__closure__ or (), strict=True):
            with contextlib.suppress(ValueError):  # a cell not yet filled
                cells.append((cell.cell_contents, f"{path}<{name}>"))
        return [*cells, *((value, f"{path}<default>") for value in held.__defaults__ or ()),
                *((value, f"{path}<{key}>") for key, value in (held.__kwdefaults__ or {}).items()),
                (getattr(held, "__wrapped__", None), path)]
    attributes = dict(vars(held)) if hasattr(held, "__dict__") else {}
    for kind in type(held).__mro__:
        for name in getattr(kind, "__slots__", ()):
            if hasattr(held, name):
                attributes[name] = getattr(held, name)
    return [(value, f"{path}.{name}") for name, value in attributes.items()]


async def test_every_route_operation_and_blob_reaches_her_through_the_share(
    nora: Opened,
) -> None:
    # Her media store over an S3 client that is never dialled.
    s3 = boto3.client("s3", endpoint_url="http://127.0.0.1:9", region_name="us-east-1",
                      aws_access_key_id="generated", aws_secret_access_key="generated")  # noqa: S106
    media = RustfsBlobStore(s3_client=s3, bucket="generated",
                            cipher=BlobCipher.from_base64("A" * 43 + "="))
    async with nora() as world, _door_over(world, media) as door:
        own = {id(door.engine), id(door.engine.sync_engine), id(door.parts.kratos_public.session)}
        ungated = _ungated(door.runner.app, own)
        # The walk found her, which a gate ends: the census is not empty by construction.
        reached = _ungated(door.parts.shared.managed, own), _ungated(media, own)
    assert ungated == [], "\n".join(ungated)
    assert all(reached)


@asynccontextmanager
async def _door_over(world: Nora, blobs: Any) -> AsyncIterator[NoraDoor]:
    """A second door of hers, on a port of its own, reading files from `blobs`."""
    deps = dataclasses.replace(world.app.deps, blobs=blobs)
    opened = await open_public_door(world.app.cfg, deps, driven=False)
    assert opened is not None
    try:
        yield opened
    finally:
        await opened.aclose()


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


class _HeldFiles:
    """Her media store, whose reads each wait in a thread until released; it counts how many
    are in it at once. `FREE` is read at once, as her own reads are."""

    FREE = "f" * 64

    def __init__(self) -> None:
        self.release, self._lock = threading.Event(), threading.Lock()
        self.inside = self.most = 0

    async def get(self, *, key: str) -> bytes:
        return await asyncio.to_thread(self._read, key)

    def _read(self, key: str) -> bytes:
        if key == self.FREE:
            return PNG
        with self._lock:
            self.inside += 1
            self.most = max(self.most, self.inside)
        try:
            self.release.wait()
            return PNG
        finally:
            with self._lock:
                self.inside -= 1


@pytest.mark.parametrize("cancelled", [False, True])
async def test_file_reads_beyond_the_doors_permits_wait_then_are_unavailable(
    nora: Opened, cancelled: bool,
) -> None:
    files = _HeldFiles()
    async with nora() as world, _door_over(world, files) as door:
        token = await sign_in(world)
        sha = "b" * 64
        document = uuid.uuid4()
        await SqlDocumentStore(world.app.deps.audit._engine).create(
            document_id=document, platform=GROUP[0], conversation_id=GROUP[1],
            created_by=world.person.person_id,
            revision=dataclasses.replace(titled("Fixture"), media=(sha,)))
        path = f"http://127.0.0.1:{door.port}/v1/files/blobs/{encode_blob_key(document, sha)}"

        async def _read(n: int) -> int:
            ranged = {"Range": "bytes=0-1"} if n % 2 else {}
            async with world.http.get(path, headers={"Authorization": f"Bearer {token}",
                                                     **ranged}) as resp:
                await resp.read()
                return resp.status

        try:
            first = [asyncio.ensure_future(_read(n)) for n in range(FILE_READS)]

            async def _in_the_store() -> bool:
                return files.inside == FILE_READS

            await until(_in_the_store)
            if cancelled:
                for read in first:
                    read.cancel()
                await asyncio.gather(*first, return_exceptions=True)
            # Her own read goes on meanwhile.
            assert await files.get(key=files.FREE) == PNG
            rest = await asyncio.gather(*(_read(n) for n in range(4)))
            held = files.inside
        finally:
            files.release.set()
        done = [] if cancelled else await asyncio.gather(*first)
    assert (files.most, held) == (FILE_READS, FILE_READS)
    assert rest == [503] * 4
    assert sorted(done) == ([] if cancelled else [200, 206])

