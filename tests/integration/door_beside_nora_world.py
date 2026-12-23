"""Nora and her public door as two processes run them: each composed from the one configuration
file, sharing nothing in memory, over real Postgres and the pinned Ory stack. Her work runner and
code sender run as `App.run` starts them; Signal is a signal-cli that keeps what she sends.
Generated placeholders throughout."""

from __future__ import annotations

import asyncio
import json
import time
import tomllib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp
import sqlalchemy as sa
import tomli_w
from aiohttp import web

from nora.__main__ import App, build_app
from nora.app.public_door_process import PublicDoorProcess, public_door_process
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    Statement,
    authored,
)
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.identity import Identifier
from nora.domain.lineage import PORTAL
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.models import NormalizedMessage
from nora.domain.resource_registry import room_address, unit_address
from nora.infra.ory import KratosClient
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import BRIDGE_WORK, MESSAGES
from tests.integration.portal_world import Echo

ROOT = Path(__file__).resolve().parents[2]
PORTAL_ORIGIN = "https://portal.example"
ORIGIN = {"Origin": PORTAL_ORIGIN}
UNIT = "family"
GROUP = ("signal", "Z3JvdXA=")
OWN_NUMBER = "+85290000100"
ROOMS = f"""
[[conversations]]
platform = "{GROUP[0]}"
id = "{GROUP[1]}"
unit = "{UNIT}"
label = "Family"
persons = []
"""
POLICY = f"""default = "deny"
[units.{UNIT}]
workspace = "default"
primary = true
{ROOMS}"""


@dataclass
class Signal:
    """The signal-cli Nora sends through, which keeps every send."""

    sends: list[dict[str, Any]] = field(default_factory=list)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/api/v1/accounts", lambda _: web.json_response([OWN_NUMBER]))
        app.router.add_post("/api/v1/rpc", self._rpc)
        app.router.add_route("*", "/{tail:.*}", lambda _: web.json_response({"ok": True}))
        return app

    async def _rpc(self, request: web.Request) -> web.Response:
        body = await request.json()
        if isinstance(body, list):  # a batch asks for nothing these tests read
            return web.json_response([{"jsonrpc": "2.0", "id": b.get("id"), "result": []}
                                      for b in body])
        if body.get("method") == "send":
            self.sends.append(body["params"])
        return web.json_response({"jsonrpc": "2.0", "id": body.get("id"),
                                  "result": {"timestamp": int(time.time() * 1000)}})

    def said(self, part: str) -> list[str]:
        return [s["message"] for s in self.sends if part in s.get("message", "")]


def write_config(
    example_config_path: Path, tmp_path: Path, ory: Any, signal_url: str, *,
    policy: str = POLICY, otp: Mapping[str, Any] | None = None, **door: Any,
) -> Path:
    """The one file both processes load: managed identity over `ory`, codes on, Signal direct
    and `[api.public]` on, with `otp` and `door` changed as asked."""
    cfg = tomllib.loads(example_config_path.read_text())
    cfg["platforms"]["signal"].update(mode="direct", base_url=signal_url)
    cfg["store"]["data_dir"] = str(tmp_path)
    cfg["doctrine"]["dir"] = str(ROOT / "nora" / "doctrine")
    cfg["dreamer"]["dir"] = str(ROOT / "nora" / "prompts" / "reflection")
    cfg["identity_file"] = str(tmp_path / "identity.toml")
    cfg["policy_file"] = str(tmp_path / "policy.toml")
    cfg["obs"]["metrics"]["port"] = 0
    cfg["obs"]["tracing"]["enabled"] = False  # a test that reads spans captures them itself
    cfg["engagement"]["trigger"]["min_interval_seconds"] = 0  # tags here come back to back
    cfg["otp"].update({"enabled": True, **(otp or {})})
    cfg["identity"] = {"backend": "managed", "managed": {
        "kratos_admin_url": ory.kratos_admin, "kratos_public_url": ory.kratos_public,
        "keto_read_url": ory.keto_read, "keto_write_url": ory.keto_write,
        "timeout_seconds": 2.0}}
    cfg.setdefault("api", {})["public"] = {
        "enabled": True, "port": 0, "portal_origin": PORTAL_ORIGIN, **door}
    (tmp_path / "identity.toml").write_text("", encoding="utf-8")
    (tmp_path / "policy.toml").write_text(policy, encoding="utf-8")
    path = tmp_path / "config.toml"
    path.write_text(tomli_w.dumps(cfg), encoding="utf-8")
    return path


def set_secrets(monkeypatch: Any) -> None:
    """The variables the configuration names, each a generated value."""
    for name, value in {
        "OMNIROUTE_API_KEY": "test-key", "NORA_OTP_SECRET": "generated-otp-secret-0123456789",
        "NORA_OTP_API_TOKEN": "generated-otp-api-token",
    }.items():
        monkeypatch.setenv(name, value)


@dataclass
class Nora:
    app: App
    model: Echo


@dataclass
class Person:
    person_id: str
    signal_uuid: str


@dataclass
class Door:
    """The door's process and one client of it, which keeps every answer it was given."""

    process: PublicDoorProcess
    http: aiohttp.ClientSession
    answers: list[str] = field(default_factory=list)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.process.port}"

    async def call(
        self, method: str, path: str, *, token: str | None = None, **kwargs: Any,
    ) -> tuple[int, Any, aiohttp.ClientResponse]:
        headers = ORIGIN if token is None else {"Authorization": f"Bearer {token}"}
        async with self.http.request(
                method, f"{self.base}{path}", headers=headers, **kwargs) as resp:
            text = await resp.text()
            self.answers.append(f"{resp.status} {dict(resp.headers)} {text}")
            return resp.status, json.loads(text or "null"), resp

    async def ask_code(self, account: str) -> tuple[int, Any]:
        status, body, _ = await self.call(
            "POST", "/v1/sign-in/code", json={"platform": "signal", "account": account})
        return status, body

    async def redeem(self, challenge: str, code: str) -> tuple[int, str]:
        """The status and the session's token, empty when none was opened."""
        status, _, resp = await self.call(
            "POST", "/v1/sign-in/session", json={"challenge_id": challenge, "code": code})
        cookie = resp.cookies.get(SESSION_COOKIE_NAME)
        return status, "" if cookie is None else cookie.value

    async def say(self, token: str, text: str, *, operation: str | None = None,
                  ) -> tuple[int, Any]:
        status, body, _ = await self.call(
            "POST", "/v1/intake/operations", token=token,
            json={"id": operation or str(uuid.uuid4()), "kind": "message", "text": text})
        return status, body

    async def portal(self, token: str) -> list[dict[str, Any]]:
        """The person's portal room as the door reads it, oldest first."""
        status, body, _ = await self.call("GET", "/v1/graph/messages?room=portal", token=token)
        assert status == 200, body
        return sorted(body["payload"]["items"], key=lambda item: int(item["id"]))

    async def answer(self, token: str) -> str:
        """Where the answer to the person's one message stands."""
        mine, = [m for m in await self.portal(token) if m["said_by"] == "person"]
        return str(mine["answer"]["state"])

    @asynccontextmanager
    async def changes(self, token: str) -> AsyncIterator[Callable[[str], Awaitable[None]]]:
        """An open change stream: wait until it tells of a collection. Its answer comes once
        what it compares against is read, so what is said after is told."""
        async with self.http.get(f"{self.base}/v1/changes",
                                 headers={"Authorization": f"Bearer {token}"}) as resp:
            assert resp.status == 200

            async def told(collection: str) -> None:
                async for raw in resp.content:
                    line = raw.decode()
                    self.answers.append(line)
                    if (line.startswith("data:")
                            and json.loads(line[5:]).get("collection") == collection):
                        return
                raise AssertionError(f"the stream ended without telling of {collection}")

            yield told


@dataclass
class Beside:
    """The one configuration file, and the processes started from it."""

    config: Path
    signal: Signal
    database_url: str

    @asynccontextmanager
    async def nora(self, model: Echo | None = None) -> AsyncIterator[Nora]:
        """Her process: composed, serving, with her work runner and code sender running."""
        app = await build_app(self.config)
        try:
            await app._serve_http(web.Application())
            app.deps.engagement._runner = model = model or Echo()
            app.deps.background.spawn(app.deps.bridge_runtime.run())
            if app.deps.otp is not None:
                app.deps.background.spawn(app.deps.otp.send_forever(interval_seconds=0.05))
            yield Nora(app, model)
        finally:
            await app.shutdown()

    @asynccontextmanager
    async def door(self) -> AsyncIterator[Door]:
        """The door's process, as `nora public-door` makes it from the same file."""
        process = public_door_process(self.config)
        await process.start()
        try:
            assert process.readiness is not None and process.readiness.ready
            async with aiohttp.ClientSession() as http:
                yield Door(process, http)
        finally:
            await process.shutdown()

    async def sign_in(self, door: Door, person: Person) -> str:
        """Ask at the door, let Nora send the code, redeem it at the door: the session's token."""
        before = len(self.signal.said("sign-in code"))
        status, body = await door.ask_code(person.signal_uuid)
        assert status == 202, body

        async def _sent() -> bool:
            return len(self.signal.said("sign-in code")) > before

        await until(_sent)
        status, token = await door.redeem(
            body["challenge_id"], self.signal.said("sign-in code")[-1].split()[0])
        assert status == 200 and token
        return token

    async def answered(self, door: Door, token: str) -> None:
        """Wait until the door tells of the one message's answer, and its turn has ended."""

        async def _told() -> bool:
            _, turns = await self.portal_rows()
            return (await door.answer(token) == "answered"
                    and all(turn["state"] == "done" for turn in turns))

        await until(_told)

    async def rows(self, table: sa.Table, *where: Any) -> list[dict[str, Any]]:
        engine = create_sql_engine(self.database_url)
        try:
            async with engine.connect() as conn:
                found = await conn.execute(sa.select(table).where(*where))
                return [dict(row) for row in found.mappings()]
        finally:
            await engine.dispose()

    async def every_row(self) -> list[str]:
        """Every row of every table, as text."""
        engine = create_sql_engine(self.database_url)
        try:
            async with engine.connect() as conn:
                tables = (await conn.execute(sa.text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"))).scalars().all()
                return [row for table in tables for row in (await conn.execute(sa.select(
                    sa.cast(sa.literal_column("held"), sa.Text)).select_from(
                        sa.table(table).alias("held")))).scalars()]
        finally:
            await engine.dispose()

    async def portal_rows(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Every line of a portal room, oldest first, and every turn owed there."""
        lines = await self.rows(MESSAGES, MESSAGES.c.platform == PORTAL)
        turns = await self.rows(BRIDGE_WORK, BRIDGE_WORK.c.platform == PORTAL)
        return sorted(lines, key=lambda row: row["id"]), turns


async def seed_person(managed: Any, kratos_admin: str) -> Person:
    """A bound person who may view and speak in the group, and talk to Nora alone."""
    person, signal_uuid = f"door-{uuid.uuid4().hex[:8]}", str(uuid.uuid4())
    async with aiohttp.ClientSession() as http:
        created, identity = await KratosClient(http, kratos_admin).create_identity(
            external_id=person, traits={"display_name": "Door Person"})
    assert identity is not None, created
    registered = await managed.bindings.register(
        person=ManagedPerson(person_id=person, lifecycle=PersonLifecycle.ACTIVE,
                             display_name="Door Person",
                             kratos_identity_id=identity.kratos_identity_id),
        account=ManagedAccount(
            account_id=str(uuid.uuid4()), person_id=person, platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", signal_uuid)}),
            state=AccountState.BOUND),
    )
    assert registered.status.value == "complete", registered
    allowed: tuple[tuple[Action, ResourceAddress], ...] = (
        (Action.VIEW, room_address(*GROUP)), (Action.SPEAK, room_address(*GROUP)),
        (Action.DIRECT, unit_address(UNIT)),
    )
    changed = await managed.statements.change(add=tuple(
        Statement(Identity(person), action, resource, Effect.ALLOW, authored())
        for action, resource in allowed), operation_id=f"seed-{uuid.uuid4().hex[:8]}")
    assert changed.status.value == "complete", changed
    assert (await managed.authority.publish()).status.value == "complete"
    return Person(person, signal_uuid)


async def answers_on_signal(world: Beside, nora: Nora, person: Person, body: str) -> None:
    """The person tags Nora in the group, as her Signal listener hands it to her dispatcher, and
    her reply goes out through Signal."""
    background = nora.app.deps.background
    loops = len(background)
    await nora.app.deps.dispatcher.on_message(NormalizedMessage(
        platform=GROUP[0], conversation_id=GROUP[1], conversation_type="group",
        sender_id=person.signal_uuid, sender_name="Door Person",
        timestamp=int(time.time() * 1000), body=body, raw={}, message_id=uuid.uuid4().hex))

    async def _replied() -> bool:
        # What the turn spawned has ended too, so nothing of it is cut short when she stops.
        return bool(world.signal.said(f"reply-to-{body}")) and len(background) <= loops

    await until(_replied)


async def until(condition: Callable[[], Awaitable[bool]]) -> None:
    """Ask `condition` until it holds; the limit only ends a test whose condition never does."""
    async with asyncio.timeout(60):
        while not await condition():  # noqa: ASYNC110 — the state is in Postgres or a process
            await asyncio.sleep(0.05)
