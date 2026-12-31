"""Shared config primitives, path resolution, settings context flags, and retired keys."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationInfo

_CONTEXT, _NO_MODEL = "settings_unread", "no_model"


def settings_unread(info: ValidationInfo) -> bool:
    """Whether the declared settings are unknown here. A rule that asks for one says nothing then:
    a start that reads them applies it, and every change of a setting does."""
    return bool(info.context and info.context.get(_CONTEXT))


def no_model(info: ValidationInfo) -> bool:
    """Whether nobody has given her a model yet. A rule about which models go together then says
    nothing."""
    return bool(info.context and info.context.get(_NO_MODEL))


class SettingsConfig(BaseModel):
    """`[settings]`: whether the declared settings are taken from this file or the database."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: Literal["file", "database"] = "file"


class ConfigError(Exception):
    """Any condition that must stop the process at startup."""


def _resolve_path(value: Path, base: Path) -> Path:
    expanded = Path(str(value)).expanduser()
    return expanded.resolve() if expanded.is_absolute() else (base / expanded).resolve()


def _resolve_context_field(instance: BaseModel, field: str, info: ValidationInfo) -> None:
    """Resolve against the config directory despite the model being frozen."""
    base = (info.context or {}).get("base") if info.context is not None else None
    if base is None:
        raise ValueError("base directory context is required to resolve paths")
    value = getattr(instance, field)
    object.__setattr__(instance, field, _resolve_path(value, base))


# Keys no code reads any more. A host's file may still hold one, so `load` drops exactly
# these and names them in the log; every other unknown key is still refused.
REMOVED_KEYS = (
    "record_query",
    "assess.nightly_at",
    "assess.rollup_diff_window_seconds",
    "assess.store_timeout_seconds",
    "assess.timezone",
    "cognition.floor_grace_seconds",
    "cognition.max_consecutive_failures",
    "cognition.max_items",
    "cognition.max_self_wakes",
    "cognition.max_self_wakes_per_day",
    "cognition.message_chars",
    "cognition.model_window_tokens",
    "cognition.overflow_window_fraction",
    "cognition.own_send_lookback_seconds",
    "cognition.own_sends_max",
    "cognition.register_lines",
    "cognition.reply_quiet_seconds",
    "cognition.rollup_delay_seconds",
    "cognition.time_floors",
    "cognition.upcoming_days",
    "computer.browse.temperature",
    "doctrine.display_name",
    "dreamer.max_unit_hold_seconds",
    "dreamer.store_timeout_seconds",
    "identity.authentication",
    "identity.managed.keto_key_env",
    "identity.managed.keto_read_url",
    "identity.managed.keto_write_url",
    "image_gen.openai_codex.responses_model",
    "lessons.batch_limit",
    "lessons.correction_quiet_seconds",
    "lessons.horizon_seconds",
    "lessons.stale_seconds",
    "media.describe.audio.chunk_max",
    "media.describe.audio.chunk_seconds",
    "media.describe.image.chunk_max",
    "media.describe.image.chunk_seconds",
    "media.sticker_description_max_chars",
    "media.sticker_prompt_max_tokens",
    "media.sticker_timeout_seconds",
    "music.crossfade_seconds",
    "otp.api_token_env",
    "social.instagram.summons.poll_seconds",
    "speech.tts.duck_gain",
    "speech.tts.duck_ramp_ms",
    "speech.wake.enabled",
    "standing.max_slot_hold_seconds",
    "standing.reasoning_effort",
    "standing.timeout_seconds",
)


def drop_removed_keys(data: dict[str, Any]) -> list[str]:
    """Delete the removed keys a parsed file holds, and return their dotted names."""
    found = []
    for name in REMOVED_KEYS:
        *sections, key = name.split(".")
        table: Any = data
        for section in sections:
            table = table.get(section) if isinstance(table, dict) else None
        if isinstance(table, dict) and key in table:
            del table[key]
            found.append(name)
    return found
