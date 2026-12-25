"""`[platforms.telegram]`: Nora's bot, reached through its bridge."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class TelegramPlatformConfig(BaseModel):
    """The bridge holds the bot's token: a process of its own, or with `webhook` one inside
    `nora work-door`, where Telegram calls Nora. Only then does Nora read what the names name."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    base_url: str = "http://telegram-bridge:18094"
    mode: Literal["bridge"] = "bridge"
    account_key: str = "default"
    credential_env: str = "TELEGRAM_BRIDGE_CREDENTIAL"  # what the bridge knows Nora by
    webhook: bool = False
    bot_token_env: str = "TELEGRAM_BOT_TOKEN"  # noqa: S105 — names a variable, not a secret
    webhook_secret_env: str = "TELEGRAM_WEBHOOK_SECRET"  # noqa: S105 — names a variable
    correlation_key_env: str = "NORA_BRIDGE_CORRELATION_KEY"
