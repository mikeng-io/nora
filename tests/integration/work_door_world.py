"""Nora as `nora work-door` composes her, over real Postgres: Telegram behind a stand-in bridge
that keeps what she sends, no other platform and no Redis address. Generated placeholders."""

from __future__ import annotations

import asyncio
import json
import time
import tomllib
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp
import sqlalchemy as sa
import tomli_w
from aiohttp import web

from nora.__main__ import work_door_process
from nora.app.bridge_reader import record_intake_event
from nora.app.telegram_inside import TelegramInside
from nora.app.work_door import WorkDoorProcess
from nora.domain.models import NormalizedMessage
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import BRIDGE_WORK
from nora.platform.bridge.envelope import Envelope, canonical_source_key
from nora.platform.bridge.rehydrate import message_to_dict
from nora.testing.scripted_agent import FakeAgentRunner
from nora.web.v1.services import issue_service_credential

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT, ROOM, UNIT = "telegram-test-1", "-1009000000001", "family"
KEY = f"telegram:{ROOM}"
SELF, SENDER = "7000000001", "5000000101"
TOKEN = "generated-bridge-token"  # noqa: S105 — generated
RECOGNISER_ENV = "NORA_SERVICE_TELEGRAM_BRIDGE"
CREDENTIAL, RECOGNISER = issue_service_credential()


@dataclass
class Bridge:
    """The Telegram bridge's door: it says who Nora is and confirms every action."""

    actions: list[dict[str, Any]] = field(default_factory=list)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/v1/self", lambda _: web.json_response(
            {"primary": SELF, "aliases": []}))
        app.router.add_get("/v1/health", lambda _: web.json_response({"ok": True}))
        app.router.add_post("/v1/actions", self._act)
        return app

    async def _act(self, request: web.Request) -> web.Response:
        self.actions.append(await request.json())
        return web.json_response({"state": "confirmed", "platform_ms": int(time.time() * 1000),
                                  "platform_ref": str(90_000 + len(self.actions))})

    @property
    def said(self) -> list[str]:
        return [a["request"]["text"] for a in self.actions if a["op"] == "send"]


@dataclass
class Model:
    """A model server: it says `text` where Nora may speak and ends any other pass at once. With
    `answers` cleared it takes a call and holds it."""

    text: str = "generated reply"
    calls: list[dict[str, Any]] = field(default_factory=list)
    refuses: bool = False
    called: asyncio.Event = field(default_factory=asyncio.Event)
    answers: asyncio.Event = field(default_factory=asyncio.Event)

    def __post_init__(self) -> None:
        self.answers.set()

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/v1/chat/completions", self._complete)
        return app

    async def _complete(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self.calls.append(body)
        self.called.set()
        await self.answers.wait()
        if self.refuses:
            return web.json_response({"error": {"message": "generated"}}, status=400)
        may_speak = "message_send" in {t["function"]["name"] for t in body.get("tools") or ()}
        spoke = any(m["role"] == "tool" for m in body["messages"])
        said = {"index": 0, "id": f"call-{len(self.calls)}", "type": "function", "function": {
            "name": "message_send", "arguments": json.dumps({"text": self.text})}}
        parts = ([({"role": "assistant", "tool_calls": [said]}, None), ({}, "tool_calls")]
                 if may_speak and not spoke
                 else [({"role": "assistant", "content": "nothing"}, None), ({}, "stop")])
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        for delta, finish in parts:
            chunk = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m",
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            await resp.write(f"data: {json.dumps(chunk)}\n\n".encode())
        await resp.write(b"data: [DONE]\n\n")
        return resp


def write_config(
    example: Path, home: Path, bridge_url: str, changed: Mapping[str, Mapping[str, Any]],
) -> Path:
    cfg = tomllib.loads(example.read_text())
    cfg["platforms"]["signal"]["enabled"] = False
    cfg["platforms"]["telegram"] = {
        "enabled": True, "base_url": bridge_url, "account_key": ACCOUNT}
    cfg["store"]["data_dir"] = str(home)
    cfg["doctrine"]["dir"] = str(ROOT / "nora" / "doctrine")
    cfg["dreamer"]["dir"] = str(ROOT / "nora" / "prompts" / "reflection")
    cfg["identity_file"] = str(home / "identity.toml")
    cfg["policy_file"] = str(home / "policy.toml")
    cfg["obs"]["metrics"]["port"] = 0
    cfg["obs"]["tracing"]["enabled"] = False
    cfg["engagement"]["trigger"]["min_interval_seconds"] = 0
    for table, values in changed.items():
        cfg.setdefault(table, {}).update(values)
    cfg["api"] = {**cfg.get("api", {}), "services": {"telegram-bridge": {
        "contracts": ["intake"], "kinds": ["intake.event"], "sources": ["telegram"],
        "platform_account": f"telegram:{ACCOUNT}", "recogniser_env": RECOGNISER_ENV}}}
    (home / "identity.toml").write_text(
        f'[persons.ash]\nname = "Ash"\n[[persons.ash.telegram]]\nuser_id = "{SENDER}"\n')
    # Named, not "*": Telegram lists no members, and without either her memory stays closed there.
    (home / "policy.toml").write_text(
        f'default = "deny"\n[units.{UNIT}]\nworkspace = "default"\nprimary = true\n'
        f'[[conversations]]\nplatform = "telegram"\nid = "{ROOM}"\nlabel = "Family"\n'
        f'persons = ["ash"]\nunit = "{UNIT}"\nproactive = true\n')
    path = home / "config.toml"
    path.write_text(tomli_w.dumps(cfg))
    return path


def message(number: int, text: str) -> Envelope:
    """One message in the room, as the bridge writes it; it calls Nora when it names her."""
    now = int(time.time() * 1000)
    said = NormalizedMessage(
        "telegram", ROOM, "group", SENDER, "Ash", now, text, {}, message_id=str(number))
    return Envelope(
        platform="telegram", account_key=ACCOUNT, kind="message",
        source_key=canonical_source_key("telegram", ACCOUNT, ROOM, "message", str(number)),
        event_id=f"v1:generated-{number}", conversation_id=ROOM, conversation_type="group",
        sender_id=SENDER, sender_name="Ash", sent_ms=now, received_ms=now, queued_ms=now,
        time_quality="upstream", message=message_to_dict(said), admission_rev=1)


@dataclass
class Door:
    process: WorkDoorProcess
    http: aiohttp.ClientSession

    @property
    def deps(self) -> Any:
        return self.process.deps

    @property
    def private_url(self) -> str:
        assert self.process.private is not None
        return f"http://127.0.0.1:{self.process.private.addresses[0][1]}"

    async def ask(self, body: Any) -> tuple[int, dict[str, Any]]:
        async with self.http.post(
                f"http://127.0.0.1:{self.process.port}/work", json=body) as resp:
            return resp.status, await resp.json()

    async def work(self, kind: str, key: str) -> dict[str, Any]:
        status, answer = await self.ask({"kind": kind, "key": key})
        assert status == (503 if answer["state"] == "unavailable" else 200), answer
        return answer


@dataclass
class World:
    config: Path
    bridge: Bridge
    database_url: str

    @asynccontextmanager
    async def door(
        self, model: FakeAgentRunner | None = None, telegram: TelegramInside | None = None,
    ) -> AsyncIterator[Door]:
        process = await work_door_process(
            self.config, port=0, private_port=0, telegram=telegram)
        await process.start()
        if model is not None:
            process.deps.engagement._runner = model  # the model is the one thing scripted
        try:
            async with aiohttp.ClientSession() as http:
                yield Door(process, http)
        finally:
            await process.shutdown()


async def record(store: SqlBridgeStore, *envelopes: Envelope) -> None:
    """Record messages as `intake` does when a bridge hands them over."""
    for envelope in envelopes:
        assert (await record_intake_event(store, envelope)).is_new


async def open_connections(world: World) -> int:
    """What the server holds open for the world's database, asked again while one is leaving."""
    observer = create_sql_engine(world.database_url)
    try:
        async with observer.connect() as conn:
            for _ in range(100):
                found = await conn.scalar(sa.text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                    " AND pid <> pg_backend_pid() AND backend_type = 'client backend'"))
                if not found:
                    return 0
                await conn.rollback()  # the view is one snapshot for each transaction
                await asyncio.sleep(0.05)  # what the server still closes is polled state
            return int(found)
    finally:
        await observer.dispose()


async def states(store: SqlBridgeStore) -> list[tuple[str, str]]:
    async with store._engine.connect() as conn:
        rows = await conn.execute(
            sa.select(BRIDGE_WORK.c.kind, BRIDGE_WORK.c.state).order_by(BRIDGE_WORK.c.id))
        return [(kind, state) for kind, state in rows]


async def rows(store: SqlBridgeStore) -> list[Any]:
    async with store._engine.connect() as conn:
        return list((await conn.execute(
            sa.select(BRIDGE_WORK).order_by(BRIDGE_WORK.c.id))).mappings())


async def change(store: SqlBridgeStore, statement: str) -> None:
    async with store._engine.begin() as conn:
        await conn.execute(sa.text(statement))
