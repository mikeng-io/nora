"""Platform transport, bridge, and work-queue configuration models."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator


class TelegramPlatformConfig(BaseModel):
    """The bridge holds the bot's token: a process of its own, or with `webhook` one inside
    `nora work-door`, where Telegram calls Nora. Only then does Nora read what the names name."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    base_url: str = "http://telegram-bridge:18094"
    mode: Literal["bridge"] = "bridge"
    account_key: str = "default"
    credential_env: str = "TELEGRAM_BRIDGE_CREDENTIAL"  # what the bridge knows Nora by
    intake_recogniser_env: str = "TELEGRAM_BRIDGE_INTAKE_RECOGNISER"
    webhook: bool = False
    bot_token_env: str = "TELEGRAM_BOT_TOKEN"  # noqa: S105 — names a variable, not a secret
    webhook_secret_env: str = "TELEGRAM_WEBHOOK_SECRET"  # noqa: S105 — names a variable
    correlation_key_env: str = "NORA_BRIDGE_CORRELATION_KEY"


def _no_direct(mode: Any) -> Any:
    if mode == "direct":
        raise ValueError('mode = "direct" is gone: Nora reaches this platform through its bridge '
                         'alone, so write mode = "bridge" or leave the line out')
    return mode


#: The mode of a platform whose bridge is the one way there is.
BridgeOnly = Annotated[Literal["bridge"], BeforeValidator(_no_direct)]


class SignalPlatformConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str = "http://signal-bridge:18090"
    account: str = ""
    # "direct" (default): base_url is signal-cli's JSON-RPC/HTTP daemon.
    # "bridge": base_url is the standalone signal-bridge's action API —
    # inbound then arrives over Nora's private door `intake`, not SSE (docs/design/platform/).
    mode: Literal["direct", "bridge"] = "direct"
    # The account leg: an explicit opaque key, NOT derived from the registered
    # number — it must equal signal-bridge's NORA_BRIDGE_ACCOUNT_KEY.
    account_key: str = "default"
    credential_env: str = "SIGNAL_BRIDGE_CREDENTIAL"  # what the bridge knows Nora by
    intake_recogniser_env: str = "SIGNAL_BRIDGE_INTAKE_RECOGNISER"
    # Resolve Nora's ID per platform: no single configured ID identifies her across networks.
    enabled: bool = False

    # Switched off, all of it may be left out. Switched on, where Signal is and as whom are
    # written down, so the default address is never one she connects to unasked.
    @model_validator(mode="after")
    def _switched_on_says_where(self) -> SignalPlatformConfig:
        missing = [name for name in ("base_url", "account") if name not in self.model_fields_set]
        if not self.base_url.strip():
            missing.append("base_url")
        if self.enabled and missing:
            raise ValueError(
                f"[platforms.signal] enabled = true needs {', '.join(missing)} "
                '(account = "" asks the signal-cli daemon)')
        return self


class DiscordPlatformConfig(BaseModel):
    """Direct mode uses Discord's own endpoints. Bridge mode delegates Gateway
    ownership and posts inbound events through `intake`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    token_env: str = "DISCORD_BOT_TOKEN"  # noqa: S105 — names an env var, not a secret
    # Exactly one process owns the Gateway connection, either the app or the bridge.
    mode: Literal["direct", "bridge"] = "direct"
    base_url: str = "http://discord-bridge:18093"
    account_key: str = "default"
    credential_env: str = "DISCORD_BRIDGE_CREDENTIAL"  # what the bridge knows Nora by
    intake_recogniser_env: str = "DISCORD_BRIDGE_INTAKE_RECOGNISER"


class WhatsAppPlatformConfig(BaseModel):
    """Use the local Baileys session as the source of WhatsApp identity so config
    cannot disagree with pairing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    base_url: str = "http://whatsapp-bridge:18081"
    mode: BridgeOnly = "bridge"
    account_key: str = "default"
    credential_env: str = "WHATSAPP_BRIDGE_CREDENTIAL"  # what the bridge knows Nora by
    intake_recogniser_env: str = "WHATSAPP_BRIDGE_INTAKE_RECOGNISER"


class InstagramPlatformConfig(BaseModel):
    """Instagram messaging uses the local bridge. Messaging and social reads share a session but
    need independent switches so an outage in one need not disable the other."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    base_url: str = "http://instagram-bridge:18082"
    mode: BridgeOnly = "bridge"
    account_key: str = "default"
    credential_env: str = "INSTAGRAM_BRIDGE_CREDENTIAL"  # what the bridge knows Nora by
    intake_recogniser_env: str = "INSTAGRAM_BRIDGE_INTAKE_RECOGNISER"


class BridgesConfig(BaseModel):
    """Durable bridge work queue settings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    lease_seconds: int = 300


class PlatformsConfig(BaseModel):
    """A model, not a free-form dict: `extra="forbid"` must keep rejecting an unknown platform name.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    signal: SignalPlatformConfig = Field(default_factory=SignalPlatformConfig)
    discord: DiscordPlatformConfig = Field(default_factory=DiscordPlatformConfig)
    whatsapp: WhatsAppPlatformConfig = Field(default_factory=WhatsAppPlatformConfig)
    instagram: InstagramPlatformConfig = Field(default_factory=InstagramPlatformConfig)
    telegram: TelegramPlatformConfig = Field(default_factory=TelegramPlatformConfig)



_QUEUE = re.compile(r"arn:aws:sqs:[a-z0-9-]+:\d{12}:[A-Za-z0-9_-]{1,75}\.fifo")
_ROLE = re.compile(r"arn:aws:iam::\d{12}:role/[\w+=,.@/-]+", re.ASCII)


class WorkQueueConfig(BaseModel):
    """Empty: nothing is sent. The queue's ARN names its region and its account too."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    queue: str = ""
    schedule_role: str = ""

    @model_validator(mode="after")
    def _names_both(self) -> WorkQueueConfig:
        if not self.queue and not self.schedule_role:
            return self
        if not _QUEUE.fullmatch(self.queue):
            raise ValueError("[work_queue] queue must be the ARN of an Amazon SQS FIFO queue")
        if not _ROLE.fullmatch(self.schedule_role):
            raise ValueError("[work_queue] schedule_role must be the ARN of an IAM role")
        return self
