"""Start the Telegram bridge (docs/design/platform/telegram.md).

Settings come from the process environment, never from config.toml. The bot
token is registered with the log redactor before anything can log."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import redis.asyncio as aioredis
from aiohttp import web

import nora.memory as memory
from nora.app.stopping import until_stopped
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.migrations_runner import database_use_from_env, start_database
from nora.obs.bootstrap import end_tracing, start_tracing_from_environment
from nora.obs.logging import setup_logging
from nora.obs.metrics import Metrics
from nora.platform.bridge.intake import IntakeSettings
from nora.platform.bridge.own_credential import (
    CREDENTIAL_ENV,
    PrivateDoor,
    say_at_host,
    serve_with_own,
)
from nora.platform.bridge.serving import end_serving, serve_not_set_up, services_from_env
from nora.platform.telegram.bot_api import DEFAULT_BASE_URL, BotApi
from nora.platform.telegram.bridge import TelegramBridge, TelegramBridgeConfig

log = logging.getLogger("telegram-bridge")


def config_from_env(env: dict[str, str]) -> TelegramBridgeConfig:
    account_key = env.get("NORA_BRIDGE_ACCOUNT_KEY", "")
    if (not account_key or account_key == "default"
            or not account_key.replace("-", "").replace("_", "").isalnum()):
        raise SystemExit("NORA_BRIDGE_ACCOUNT_KEY must be a set, opaque [a-z0-9_-] value")
    bot_token = env.get("TELEGRAM_BOT_TOKEN", "")
    if not bot_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is required")
    return TelegramBridgeConfig(
        account_key=account_key, services=services_from_env(env), bot_token=bot_token,
        api_base=DEFAULT_BASE_URL,  # not a setting: the token goes wherever this points
        port=int(env.get("NORA_BRIDGE_PORT", "18094")),
        redis_url=env.get("NORA_REDIS_URL", ""),
        intake=IntakeSettings.from_env(env),
        database_url=env["DATABASE_URL"],
        journal_path=Path(env["NORA_BRIDGE_JOURNAL"]),
        projection_dir=Path(env.get("NORA_BRIDGE_PROJECTION_DIR", "/bridge-projection")),
        correlation_key=bytes.fromhex(env["NORA_BRIDGE_CORRELATION_KEY"]),
        key_version=int(env.get("NORA_BRIDGE_CORRELATION_KEY_VERSION", "1")),
    )


async def run(cfg: TelegramBridgeConfig, env: dict[str, str]) -> None:
    """Until it is cancelled. An update it was reading then is not confirmed and comes again."""
    engine = start_database(cfg.database_url, **database_use_from_env(env))
    bridge = TelegramBridge(
        cfg, api=BotApi(cfg.bot_token, base_url=cfg.api_base),
        redis_client=None if cfg.intake else aioredis.from_url(cfg.redis_url),
        store=SqlBridgeStore(engine),
        metrics=Metrics(),
        effects=memory.EffectRecorder(memory.wire.bridge_act_envelope(engine)))
    publisher = asyncio.ensure_future(bridge.publish())
    clearing = asyncio.ensure_future(bridge.keep_clearing())
    runner = web.AppRunner(bridge.routes(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", cfg.port).start()  # noqa: S104 — private nora network, token-authed
    try:
        await bridge.capture()
        # Reading stopped for good in this process (refused token, a second reader or
        # webhook, a broken journal). Keep answering health and sends so the operator sees why.
        await asyncio.Event().wait()
    finally:
        await end_serving(runner, bridge.records)
        publisher.cancel()
        clearing.cancel()
        await bridge.close()
        await engine.dispose()


def _waiting(env: dict[str, str]) -> Coroutine[Any, Any, None]:
    return serve_not_set_up("telegram", services=services_from_env(env),
                            port=int(env.get("NORA_BRIDGE_PORT", "18094")))


async def _with_the_hosts(env: dict[str, str], door: PrivateDoor) -> None:
    telling = asyncio.ensure_future(say_at_host(door))
    try:
        await run(config_from_env(env), env)
    finally:
        telling.cancel()


def serving(env: dict[str, str]) -> Coroutine[Any, Any, None]:
    """The bridge, or without a bot token the wait for one: no reader, journal or database. Where
    it was told of Nora's private door, it takes there what was given to her."""
    door = PrivateDoor.from_env(env)
    if env.get("TELEGRAM_BOT_TOKEN"):
        return run(config_from_env(env), env) if door is None else _with_the_hosts(env, door)
    if door is None:
        return _waiting(env)
    config_from_env({**env, "TELEGRAM_BOT_TOKEN": "0:none"})  # a wrong setting stops the start
    return serve_with_own(
        door, waiting=lambda: _waiting(env),
        running=lambda token: run(config_from_env({**env, "TELEGRAM_BOT_TOKEN": token}), env))


def main() -> None:
    env = dict(os.environ)
    secrets = [env.get(k, "") for k in ("TELEGRAM_BOT_TOKEN", "NORA_BRIDGE_CORRELATION_KEY",
                                         CREDENTIAL_ENV,
                                         # The variable that holds the collector's credential.
                                         env.get("NORA_TRACING_HEADERS_ENV", ""))]
    setup_logging(service="telegram-bridge", level=env.get("NORA_LOG_LEVEL", "INFO"),
                  format="json", secrets=[s for s in secrets if s])
    start_tracing_from_environment(env, service_name="telegram-bridge")
    asyncio.run(until_stopped(serving(env)))
    end_tracing()


if __name__ == "__main__":
    main()
