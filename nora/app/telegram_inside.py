"""The Telegram bridge inside Nora's own process, for `[platforms.telegram] webhook`: its part of
her API, where her replies leave as from any bridge, and the address that Telegram calls."""

from __future__ import annotations

import asyncio
import functools
from contextlib import AbstractAsyncContextManager, nullcontext
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.typedefs import Handler
from sqlalchemy.ext.asyncio import AsyncEngine

import nora.memory as memory
from nora.app.bridge_reader import record_intake_event
from nora.app.startup import StartupError
from nora.engagement.stages.indicate import ACK
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.engine import create_sql_engine, one_piece_of_work
from nora.obs.health import serve
from nora.people import ManagedSenders, ory_session
from nora.platform.bridge.intake import IntakeSettings
from nora.platform.bridge.projection import ProjectionPublisher
from nora.platform.bridge.serving import bridge_services
from nora.platform.telegram.bot_api import DEFAULT_BASE_URL, BotApi
from nora.platform.telegram.bridge import TelegramBridge, TelegramBridgeConfig
from nora.platform.telegram.webhook import TelegramWebhook
from nora.web.v1.services import recogniser_of

HOST, WEBHOOK_PORT = "127.0.0.1", 9113
#: How long a start or a call waits for Telegram to say who the bot is; until then it is refused.
IDENTITY_SECONDS = 5.0


class TelegramInside:
    """`open` before Nora is composed, because she asks a bridge who she is; `listen` once she can
    record. Without the setting both do nothing."""

    def __init__(self, *, api_base: str = DEFAULT_BASE_URL, port: int = WEBHOOK_PORT) -> None:
        self._api_base, self._port = api_base, port
        self._bridge: TelegramBridge | None = None
        self._engine: AsyncEngine | None = None
        self._projection: ProjectionPublisher | None = None
        self._senders: ManagedSenders | None = None  # it disposes of the engine
        self._identifying: asyncio.Task[bool] | None = None
        self._runners: list[web.AppRunner] = []
        self._secret = ""

    @property
    def port(self) -> int:
        return int(self._runners[-1].addresses[0][1])

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            raise RuntimeError("the Telegram bridge is not open")
        return self._engine

    async def identified(self) -> None:
        """Wait a while until Telegram has said who the bot is; `StartupError` when it refuses."""
        if self._identifying is None:
            return
        done, _ = await asyncio.wait({self._identifying}, timeout=IDENTITY_SECONDS)
        if done and not self._identifying.result():
            raise StartupError("[platforms.telegram] Telegram refused the bot token")

    async def ask_again(self) -> None:
        """Ask Telegram anew who the bot is, so that the bridge's health tells of now and not of
        this process's start. Nothing without the setting, or before Telegram first answered."""
        if self._bridge is None or self._identifying is None or not self._identifying.done():
            return
        try:
            await asyncio.wait_for(self._bridge.identify(), IDENTITY_SECONDS)
        except TimeoutError:
            self._bridge.state = "unreachable"

    async def _admit(self) -> None:
        # In the call as well: between two calls this process may be frozen and hear nothing.
        await self.identified()
        if self._projection is not None:
            await self._projection.tick()

    def one_piece_of_work(self) -> AbstractAsyncContextManager[None]:
        return nullcontext() if self._engine is None else one_piece_of_work(self._engine)

    async def open(self, cfg: Any) -> None:
        settings = cfg.platforms.telegram
        if not (settings.enabled and settings.webhook):
            return
        address = urlsplit(settings.base_url)
        if address.hostname != HOST or not address.port:
            raise StartupError(
                f"[platforms.telegram] webhook needs base_url = \"http://{HOST}:<port>\", "
                "where its own bridge answers her")
        names = (settings.bot_token_env, settings.webhook_secret_env,
                 settings.correlation_key_env, cfg.store.database_url_env)
        values = [cfg.credentials.get(name, "") for name in names]
        if missing := [name for name, value in zip(names, values, strict=True) if not value]:
            raise StartupError(f"[platforms.telegram] webhook needs {', '.join(missing)}")
        token, self._secret, key, database_url = values
        # Only Nora in this process asks this bridge. One that is not set admits nobody, and she
        # says so when she looks for her bridges.
        credential = cfg.credentials.get(settings.credential_env, "")
        kept = Path(cfg.store.data_dir) / "bridge-projection"
        kept.mkdir(parents=True, exist_ok=True)
        self._engine = engine = create_sql_engine(
            database_url, keep_connections=cfg.store.keep_connections)
        self._senders = senders = ManagedSenders(engine, cfg.credentials, ory_session)
        self._projection = ProjectionPublisher(
            platform="telegram", config_path=Path(), out_dir=kept,
            account_key=settings.account_key, config_loader=lambda _: cfg, ack_emoji=ACK,
            read_senders=lambda cfg, policy, platform: senders.read(
                cfg.identity.managed, policy, platform))
        try:
            self._bridge = TelegramBridge(
                TelegramBridgeConfig(
                    account_key=settings.account_key, bot_token=token,
                    services=bridge_services(recogniser_of(credential) if credential else ""),
                    api_base=self._api_base, port=address.port, redis_url="",
                    database_url=database_url, projection_dir=kept,
                    correlation_key=bytes.fromhex(key), key_version=1,
                    # Telegram keeps what is not recorded yet: the journal and its way out rest.
                    journal_path=kept / "unused", intake=IntakeSettings("", "")),
                api=BotApi(token, base_url=self._api_base), redis_client=None,
                store=SqlBridgeStore(engine),
                effects=memory.EffectRecorder(memory.wire.bridge_act_envelope(engine)))
        except ValueError as exc:
            raise StartupError(f"[platforms.telegram] webhook: {exc}") from exc
        await self._projection.tick()  # a reply's room is looked up there too
        self._identifying = asyncio.create_task(self._bridge.identify())
        self._runners.append(await serve(self._bridge.routes(), address.port, host=HOST))

    async def listen(self, store: SqlBridgeStore) -> None:
        if self._bridge is None or self._projection is None:
            return
        routes = TelegramWebhook(
            self._bridge, secret=self._secret, admit=self._admit,
            record=functools.partial(record_intake_event, store)).routes()

        @web.middleware
        async def whole(request: web.Request, handler: Handler) -> web.StreamResponse:
            async with one_piece_of_work(store._engine), self.one_piece_of_work():
                return await handler(request)

        routes.middlewares.append(whole)
        self._runners.append(await serve(routes, self._port, host=HOST))

    async def close(self) -> None:
        for runner in reversed(self._runners):
            await runner.cleanup()
        if self._identifying is not None:
            self._identifying.cancel()
            await asyncio.gather(self._identifying, return_exceptions=True)
        for part in (self._projection, self._bridge, self._senders):
            if part is not None:
                await part.close()
