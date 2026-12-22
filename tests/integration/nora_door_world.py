"""One composed Nora serving the public door herself, over real Postgres and the pinned Ory stack:
a signal-cli of its own that keeps what she sends, a Discord bridge that lists one server's
channels, and one person she knows. Shared by the door-in-Nora integration tests; it builds no
route itself. Generated placeholders throughout."""

from __future__ import annotations

import asyncio
import json
import time
import tomllib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp
import tomli_w
from aiohttp import web

from nora.__main__ import App, build_app
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    Statement,
    authored,
)
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.resource_registry import room_address, space_address, unit_address
from nora.infra.ory import KratosClient

ROOT = Path(__file__).resolve().parents[2]
PORTAL_ORIGIN = "https://portal.example"
UNIT = "family"
GROUP, KITCHEN = ("signal", "Z3JvdXA="), ("signal", "a2l0Y2hlbg==")
GUILD, CHANNEL = "100000000000000301", "100000000000000302"
OWN_NUMBER = "+85290000100"
POLICY = f"""default = "deny"
[units.{UNIT}]
workspace = "default"
primary = true
[[conversations]]
platform = "{GROUP[0]}"
id = "{GROUP[1]}"
unit = "{UNIT}"
label = "Family"
persons = []
[[conversations]]
platform = "{KITCHEN[0]}"
id = "{KITCHEN[1]}"
unit = "{UNIT}"
label = "Kitchen"
persons = []
[[conversations]]
platform = "discord"
guild = "{GUILD}"
unit = "{UNIT}"
label = "Zone"
persons = []
"""


@dataclass
class Transports:
    """What Nora sent through her fake signal-cli, and the Discord bridge's listing."""

    sends: list[dict[str, Any]] = field(default_factory=list)
    channels: dict[str, str] = field(default_factory=lambda: {CHANNEL: "general"})

    def signal(self) -> web.Application:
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

    def discord(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/v1/self", lambda _: web.json_response(
            {"primary": "100000000000000399", "aliases": []}))
        app.router.add_get("/v1/health", lambda _: web.json_response(
            {"ok": True, "degraded": False}))
        app.router.add_post("/v1/reads", self._reads)
        return app

    async def _reads(self, request: web.Request) -> web.Response:
        body = await request.json()
        if body.get("op") != "channels" or body["params"].get("guild_id") != GUILD:
            return web.json_response({"available": False, "value": None,
                                      "reason": "cache_unavailable"})
        return web.json_response({"available": True,
                                  "value": {"channels": dict(self.channels), "threads": {}}})


def nora_config(
    example_config_path: Path, tmp_path: Path, ory: Any, *, signal_url: str, discord_url: str,
    **door: Any,
) -> Path:
    """The example configuration with managed identity over `ory`, codes on, Signal direct,
    Discord bridged, and `[api.public]` served by Nora unless `door` says otherwise."""
    cfg = tomllib.loads(example_config_path.read_text())
    cfg["platforms"]["signal"].update(mode="direct", base_url=signal_url)
    cfg["platforms"]["discord"].update(enabled=True, mode="bridge", base_url=discord_url)
    cfg["store"]["data_dir"] = str(tmp_path)
    cfg["doctrine"]["dir"] = str(ROOT / "nora" / "doctrine")
    cfg["dreamer"]["dir"] = str(ROOT / "nora" / "prompts" / "reflection")
    cfg["identity_file"] = str(tmp_path / "identity.toml")
    cfg["policy_file"] = str(tmp_path / "policy.toml")
    cfg["obs"]["metrics"]["port"] = 0
    cfg["otp"]["enabled"] = True
    cfg["identity"] = {"backend": "managed", "managed": {
        "kratos_admin_url": ory.kratos_admin, "kratos_public_url": ory.kratos_public,
        "keto_read_url": ory.keto_read, "keto_write_url": ory.keto_write,
        "timeout_seconds": 2.0}}
    cfg.setdefault("api", {})["public"] = {
        "served_by": "nora", "port": 0, "portal_origin": PORTAL_ORIGIN, "pool_size": 2,
        "statement_timeout_seconds": 1.0, **door}
    (tmp_path / "identity.toml").write_text("", encoding="utf-8")
    (tmp_path / "policy.toml").write_text(POLICY, encoding="utf-8")
    path = tmp_path / "config.toml"
    path.write_text(tomli_w.dumps(cfg), encoding="utf-8")
    return path


def nora_secrets(monkeypatch: Any) -> None:
    """The variables her configuration names, each a generated value."""
    for name, value in {
        "OMNIROUTE_API_KEY": "test-key", "NORA_OTP_SECRET": "generated-otp-secret-0123456789",
        "NORA_OTP_API_TOKEN": "generated-otp-api-token", "NORA_BRIDGE_TOKEN": "generated-bridge",
        # Never dialled: the stream readers run only in `App.run`, which these tests do not run.
        "NORA_REDIS_URL": "redis://127.0.0.1:9/0",
    }.items():
        monkeypatch.setenv(name, value)


@dataclass
class Person:
    """One person she knows: their Signal account, the Signal group and the Discord server."""

    person_id: str
    signal_uuid: str


async def seed_person(app: App, ory: Any) -> Person:
    """A bound person allowed to view the group and the server, and `direct` on the unit."""
    managed = app.deps.managed_services
    person, signal_uuid = f"door-{uuid.uuid4().hex[:8]}", str(uuid.uuid4())
    async with aiohttp.ClientSession() as http:
        created, identity = await KratosClient(http, ory.kratos_admin).create_identity(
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
    await grant(app, person, Action.VIEW, room_address(*GROUP))
    await grant(app, person, Action.VIEW, room_address(*KITCHEN))
    await grant(app, person, Action.VIEW, space_address("discord", GUILD))
    await grant(app, person, Action.DIRECT, unit_address(UNIT))
    return Person(person, signal_uuid)


async def grant(
    app: App, person: str, action: Action, resource: ResourceAddress, *,
    effect: Effect = Effect.ALLOW, services: Any = None,
) -> None:
    """One statement about `person`, published through `services`, else Nora's own."""
    managed = services if services is not None else app.deps.managed_services
    changed = await managed.statements.change(add=(
        Statement(Identity(person), action, resource, effect, authored()),
    ), operation_id=f"seed-{uuid.uuid4().hex[:8]}")
    assert changed.status.value == "complete", changed
    assert (await managed.authority.publish()).status.value == "complete"


@asynccontextmanager
async def serving(config: Path) -> AsyncIterator[App]:
    """Her composition, with her health listener and both doors opened as `App.run` opens them;
    her loops are not started, so a test drives what it needs."""
    app = await build_app(config)
    try:
        await app._serve_http(web.Application())
        yield app
    finally:
        await app.shutdown()


async def until(condition: Callable[[], Awaitable[bool]], *, seconds: float = 15.0) -> None:
    """Ask `condition` until it holds, failing after `seconds`."""
    deadline = time.monotonic() + seconds
    while not await condition():
        assert time.monotonic() < deadline, "the condition never held"
        await asyncio.sleep(0.05)


def sent_code(sends: list[dict[str, Any]]) -> str:
    """The six digits of the one sign-in code she sent."""
    texts = [s["message"] for s in sends if "sign-in code" in s.get("message", "")]
    assert len(texts) == 1, texts
    return texts[0].split()[0]


def lines(body: bytes) -> list[dict[str, Any]]:
    """The events a change stream wrote, each `data:` line parsed."""
    return [json.loads(line[5:]) for line in body.decode().splitlines()
            if line.startswith("data:")]
