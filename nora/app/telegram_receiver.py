"""Telegram's messages taken in by a process of their own: each update is recorded, a nudge starts
Nora for it, and nothing else of her is loaded. The bridge is the one of `TelegramInside`.

It serves an installation where nothing runs between messages (docs/design/platform/telegram.md),
whose first message after a quiet time waits for this process to start."""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from nora.app.startup import StartupError
from nora.app.stopping import run_until_stopped
from nora.app.telegram_inside import TelegramInside
from nora.config import Config, ConfigError, load
from nora.domain.work_nudges import WorkNudges
from nora.infra.sql.bridge_store import SqlBridgeStore
from nora.infra.sql.work_nudges import send_after_commit
from nora.infra.version import VersionManifest
from nora.infra.work_queue import work_queue
from nora.obs import bootstrap
from nora.obs.errors import setup_errors
from nora.obs.logging import setup_logging

log = logging.getLogger("nora.app.telegram_receiver")

SERVICE = "telegram-receiver"


class TelegramReceiver:
    """`nudges` stands in for the queue that `[work_queue]` names."""

    def __init__(
        self, cfg: Config, *, nudges: WorkNudges | None = None,
        telegram: TelegramInside | None = None,
    ) -> None:
        settings = cfg.platforms.telegram
        if not (settings.enabled and settings.webhook):
            raise StartupError("[platforms.telegram] enabled and webhook must both be true")
        sent = nudges if nudges is not None else work_queue(cfg.work_queue)
        if sent is None:
            # Recorded and never answered would look like silence.
            raise StartupError("[work_queue] queue is unset: nothing would start Nora's work")
        self.cfg, self._nudges = cfg, sent
        self.telegram = telegram or TelegramInside()

    async def start(self) -> None:
        await self.telegram.open(self.cfg)
        engine = self.telegram.engine
        send_after_commit(engine, self._nudges)
        await self.telegram.identified()
        await self.telegram.listen(SqlBridgeStore(engine))
        log.info("telegram receiver listening on port %s", self.telegram.port)

    async def run(self) -> None:
        await self.start()
        await asyncio.Event().wait()

    async def shutdown(self) -> None:
        await self.telegram.close()


def start_telling(cfg: Config) -> None:
    """Its errors and its spans, to where the settings send them."""
    running = VersionManifest().current().entry
    release = running.version if running is not None else ""
    errors = cfg.obs.errors
    setup_errors(enabled=errors.enabled, dsn_env=errors.dsn_env, credentials=cfg.credentials,
                 environment=errors.environment, release=release)
    bootstrap.start_tracing(
        cfg.obs.tracing, service_name=SERVICE, service_version=release,
        environment=errors.environment, credentials=cfg.credentials, strangers_call=True)


async def receive(config_path: Path) -> int:
    """Take updates until a stop signal; refused, it opens no port and answers 1."""
    setup_logging(service=SERVICE, level="INFO", format="json", secrets=[])
    try:
        cfg = load(config_path, require_secrets=False, reads_settings=False)
        setup_logging(service=SERVICE, level=cfg.obs.logging.level, format=cfg.obs.logging.format,
                      secrets=cfg.redaction_values())
        process = TelegramReceiver(cfg)
        start_telling(cfg)
        await run_until_stopped(process)
    except (ConfigError, StartupError) as exc:
        log.error("telegram receiver not started: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m nora.app.telegram_receiver")
    parser.add_argument("--config", default="config.toml")
    raise SystemExit(asyncio.run(receive(Path(parser.parse_args().config))))
